"""Clipto Mining: putting the links in.

One thread, looking every few seconds at the library alone. For a video that
belongs to a campaign it makes one submission per post, asks the publisher for
a post's public link when the post is due, and puts the link in: through
Content Rewards' connection (campaigns/content_rewards.py), or in the site's
own form in the background browser when the campaign isn't open to that. Later
it asks how the review went.

The publisher's own thread can be held up by an upload, and a link has to be in
within half an hour of posting, so this one asks for itself, about the posts it
waits for and no others.

A link never goes in twice. The row says `sending` before anything leaves the
PC, with a key that was saved with the link. After a cut-off or a lost answer
the connection is asked again with that same key; the form is never pressed a
second time: the person's list says whether it went in, and when it can't, the
row says so. A row goes one way or the other, never both.

A campaign on Vyro has its own form and no connection: server/clipto_vyro.py.

The site judges every link. Its answer is kept as its words, nothing more.

The rest of Clipto Mining (server/clipto.py) meets this file through the
database and through start, stop, take_off, cancel_links and left.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path

from campaigns import content_rewards as cr
from campaigns import queue, statemachine, urls
from campaigns.model import PRE_SEND, json_field, parse_utc, platform_label
from core import storage_hold
from core.state import StateDB
from server import posts, unfinished

EVERY_S = 5.0
CONNECTION, FORM = "content_rewards", "browser"
WAITING = ("waiting_publication", "waiting_url")

#: Same key again after a lost answer: quickly at first, every two minutes for
#: the half hour a link has, then hourly for a day.
AGAIN = (15, 30, 60, *(120,) * 14, *(3600,) * 24)
SOFT_WAIT_S = 5 * 60            # a refusal that can pass: a new key after this
FORM_WAIT_S = 90                # how long the form waits for the browser's other work
IN_TIME_S = 30 * 60             # how long after posting that is worth trying
SIGNED_OUT_S = 48 * 3600        # a link waits this long for a new sign-in
PARKED_S = 24 * 3600            # and this long for the campaign's page to be read
REVIEW_DAYS = 30
REVIEWS_PER_LOOK = 5
CUT_OFF_S = 300                 # a send this old was cut off, whoever started it
REF_AGAIN_S = 10 * 60
KEEP_MINUTES = 10               # a post due sooner than this is left alone

#: `error` of a row that waits for the campaign's page to be read again.
PARKED = "permission_denied"

SIGN_IN = "Sign in again"
SIGN_IN_WRITE = "Sign in again and choose Read and write"
REFUSED = "Content Rewards refused this link"
TOO_MANY = "Too many of your clips wait for approval on Content Rewards"
NOT_FOUND = "Content Rewards can't find this post"
NO_ANSWER = "Content Rewards didn't answer. Trying again."
GAVE_UP = "Content Rewards didn't answer for a day"
MAYBE = "Check Content Rewards: it may have gone in"
ENDED = "The campaign ended"
REMOVED = "The campaign was removed"
TAKEN_OFF = "The post was taken off the schedule"
POSTED_AGAIN = "You posted this clip again yourself"
NO_SIGN_IN = "Nobody signed in to Content Rewards again in time"
CANT_JOIN = "Content Rewards doesn't take this link"

# What a refusal is about, in the site's words. Only for refusals that can pass
# by themselves or by one thing the person does.
_NOT_LINKED = re.compile(r"(?i)\b(?:link|connect) (?:your|a|an|the)\b.{0,60}\baccounts?\b"
                         r"|\baccounts?\b.{0,80}\b(?:isn'?t|not|hasn'?t|haven'?t|no longer)\b.{0,40}\b(?:linked|connected)\b"
                         r"|\bno\b.{0,30}\baccounts?\b.{0,30}\b(?:linked|connected)\b|\baccounts? (?:is|are) missing\b")
_TOO_MANY = re.compile(r"(?i)\btoo many\b|\b(?:aren'?t|not|until)\b.{0,40}\bapproved\b|\breached\b.{0,40}\blimit\b")

#: The browser said this before it pressed anything.
_FORM_LATER = frozenset({"no_app", "busy", "signin_open", "offline", "no_browser", "blocked", "not_allowed", "changed",
                         "robot_check", "resting"})


#: The longest wait next_look gives.
LONGEST_WAIT_S = 15 * 60


def first_look(due: float) -> float:
    return due + 45


def next_look(due: float, now: float) -> float:
    """When a post that isn't live yet is asked about again."""
    age = now - due
    if age < 45:
        return first_look(due)
    return now + (60 if age < 10 * 60 else 120 if age < 28 * 60 else LONGEST_WAIT_S)


def on_its_way(row, after: str):
    """A link that is going in, or a look that says whether it did: closing
    the app names it, and a move of the library waits for it."""
    return unfinished.during("campaign_link", [row["clip_id"]], after=after)


def _without(campaigns, rows: list) -> list:
    return [r for r in rows if r["campaign_id"] not in campaigns]


class Links:
    """The work, one look at a time. `bridge` gives the way to the background
    browser when a form is needed; `emit` gets an event when something the
    page shows changed."""

    def __init__(self, data_dir, *, bridge=None, http=None, emit=None, clock=time.time):
        self.data_dir = Path(data_dir)
        self.bridge, self.emit, self.clock = bridge, emit, clock
        self.http = http or cr.Http()
        self.started = clock()
        # campaign -> (when its cmp_ id is looked for again, what to say until then)
        self._refs: dict[int, tuple[float, str | None]] = {}
        self._stop = threading.Event()

    # ---- one look ------------------------------------------------------------------------------

    def look(self, d: StateDB) -> None:
        """Everything that is due now. Never raises."""
        self._each("make submissions", self._attach, [d])
        vyro = {int(r["id"]) for r in d.conn.execute("SELECT id FROM campaigns WHERE site = 'vyro'")}
        self._each("settle a link", lambda row: self._settle(d, row), _without(vyro, d.site_submissions("sending")))
        asked: set[str] = set()
        self._each("follow a post", lambda row: self._follow(d, row, asked), d.site_submissions(*WAITING), d)
        self._each("put a link in", lambda row: self._send(d, row), _without(vyro, d.site_submissions("ready")), d)
        if d.clipto_on() and d.clipto_signin()["api"] == "ok":
            self._each("ask about a review", lambda row: self._review(d, row), self._reviews_due(d, vyro), d)
        if vyro:
            from server import clipto_vyro

            clipto_vyro.look(self, d, vyro)

    def _each(self, what: str, do, rows, d: StateDB | None = None) -> None:
        for row in rows:
            if self._stop.is_set() or storage_hold.held():
                return
            try:
                do(row)
            except statemachine.NotAllowed:
                continue        # it changed meanwhile: what did that stands
            except Exception as e:
                # Never the exception's text: it can hold a request.
                print(f"  Clipto Mining: couldn't {what} ({type(e).__name__}).")
                if d is not None:
                    d.set_submission(int(row["id"]), expect=(row["status"],), next_attempt_at=self.clock() + 60)

    def _apply(self, d: StateDB, row, event: str, **fields):
        after = statemachine.apply(d, int(row["id"]), event, now=self.clock(), **fields)
        self._tell({"type": "clipto"})
        return after

    def _tell(self, event: dict) -> None:
        if self.emit is not None:
            try:
                self.emit(event)
            except Exception:
                print("  Clipto Mining: couldn't tell the window.")

    def _say(self, d: StateDB, row, reason: str, **fields) -> None:
        """A row that waits, and why."""
        if row["status_reason"] != reason or fields:
            d.set_submission(int(row["id"]), expect=(row["status"],), status_reason=reason, **fields)
            if row["status_reason"] != reason:
                self._tell({"type": "clipto"})

    # ---- a submission for every post --------------------------------------------------------------

    def _attach(self, d: StateDB) -> None:
        for item in d.clipto_items_to_attach():
            made = queue.attach_for_watch(d, watch={"id": item["watch_id"]}, item=item,
                                          campaign_ids=[int(item["clipto_campaign_id"])], now=self.clock())
            if made:
                self._tell({"type": "clipto"})

    # ---- the post's link ---------------------------------------------------------------------------

    def _follow(self, d: StateDB, row, asked: set[str]) -> None:
        now, sub = self.clock(), dict(row)
        campaign = d.get_campaign(int(sub["campaign_id"]))
        over = self._over(campaign)
        if over:
            self._apply(d, row, "cancel", status_reason=over)
            return
        if campaign["site"] != "vyro":
            self._ref(d, campaign)      # before the first link, so nothing waits for it then
        post = urls.provider_row(d, sub)
        if post is not None and post["state"] == "removed":
            self._apply(d, row, "cancel", status_reason=TAKEN_OFF)
            return
        if post is not None and sub["origin"] == "watch" and post["campaign_id"] != campaign["id"]:
            self._apply(d, row, "cancel", status_reason=POSTED_AGAIN)
            return
        due = posts.due_time(post, now=now).timestamp() if post is not None else now
        if not (post is not None and post["state"] == "published" and post["post_url"]):
            planned = float(sub["next_attempt_at"] or 0)
            if post is not None and now < first_look(due):
                if planned != first_look(due):
                    d.set_submission(int(sub["id"]), expect=(sub["status"],), next_attempt_at=first_look(due))
                return
            if now < planned <= now + LONGEST_WAIT_S:       # further off: the post was moved to an earlier time
                return
            if post is not None and post["request_id"] and post["provider"] == "woopsocial" \
                    and post["state"] in ("queued", "processing", "published") and post["request_id"] not in asked:
                asked.add(post["request_id"])
                self._ask_publisher(d, post["request_id"], now)
        after = queue.follow(d, row, now=now)
        if after is not None:
            self._tell({"type": "clipto"})
        after = d.get_submission(int(sub["id"]))
        if after["status"] in WAITING:
            # One that isn't on WoopSocial (yet) is only looked up here, so it
            # is looked at often: once it is sent, its time counts from then.
            here = post is None or post["state"] not in ("queued", "processing", "published") or not post["request_id"]
            d.set_submission(int(sub["id"]), expect=WAITING, next_attempt_at=now + 60 if here else next_look(due, now))

    def _ask_publisher(self, d: StateDB, request_id: str, now: float) -> None:
        from publish.errors import PublishError
        from server import woopsocial_service as woop

        try:
            woop.refresh_in_flight(d, self.data_dir, ids=[request_id], now=now)
        except PublishError:
            print("  Clipto Mining: WoopSocial couldn't be asked about a post.")

    @staticmethod
    def _over(campaign) -> str:
        """Why nothing goes into this campaign any more; '' while it may."""
        if campaign is None or int(campaign["archived"] or 0) or not int(campaign["enabled"] or 0):
            return REMOVED
        return ENDED if campaign["ended_at"] else ""

    def _ref(self, d: StateDB, campaign, *, again: bool = False) -> str | None:
        """The connection's id for a campaign: '' when it has none there (its
        links go through the form), None when that can't be asked now."""
        if campaign["site_ref"] and not again:
            return str(campaign["site_ref"])
        now, cid = self.clock(), int(campaign["id"])
        until, said = self._refs.get(cid, (0.0, None))
        if not again and now < until:
            return said
        if d.clipto_signin()["api"] != "ok":
            return None
        facts = json_field(campaign["facts"], {})
        try:
            ref = cr.find_campaign(d, self.data_dir, self.http, name=campaign["name"],
                                   created=str(facts.get("created") or ""), now=now)
        except cr.ApiError as e:
            if e.code == "signed_out":
                self._signed_out(e.just_now)
            self._refs[cid] = (now + 60, None)
            return None
        self._refs[cid] = (now + REF_AGAIN_S, ref)
        if ref != campaign["site_ref"]:
            d.set_campaign(cid, site_ref=ref)
        return ref

    # ---- putting it in --------------------------------------------------------------------------------

    def _settle(self, d: StateDB, row) -> None:
        """A send that was cut off."""
        started = float(row["sending_started_at"] or 0)
        if started >= self.started and 0 <= self.clock() - started < CUT_OFF_S:
            return      # somebody else's, on its way (a time still to come: the PC's clock was set back)
        if row["method"] == CONNECTION:
            self._apply(d, row, "send_resume")
        else:
            with on_its_way(row, "looks_next"):
                self._was_it_pressed(d, row)

    def _send(self, d: StateDB, row) -> None:
        now = self.clock()
        campaign = d.get_campaign(int(row["campaign_id"]))
        over = self._over(campaign)
        if over:
            self._apply(d, row, "cancel", status_reason=over)
            return
        if row["error"] == PARKED:
            self._parked(d, row, campaign, now)
            return
        if float(row["next_attempt_at"] or 0) > now:
            return
        signed_in = d.clipto_signin()
        if signed_in["api"] != "ok" or (row["method"] == FORM and signed_in["site"] == "ended"):
            if now - self._live_since(row) > SIGNED_OUT_S:
                self._apply(d, row, "give_up", status_reason=NO_SIGN_IN)
            elif row["status_reason"] not in (SIGN_IN, SIGN_IN_WRITE):
                self._say(d, row, SIGN_IN)
            return
        if row["method"] == CONNECTION:
            ref = self._ref(d, campaign)
            if ref:
                with on_its_way(row, "carries_on"):     # with the same key (_settle), so it goes in once
                    self._by_connection(d, self._keyed(d, row), campaign, ref)
                return
            if ref is None:
                self._later(d, row, now)
                return
            # Not open to the connection: the form, from here on and for good.
            if not d.set_submission(int(row["id"]), expect=("ready",), match={"method": CONNECTION}, method=FORM):
                return
            row = d.get_submission(int(row["id"]))
        with on_its_way(row, "looks_next"):
            self._by_form(d, self._keyed(d, row), campaign)

    @staticmethod
    def _live_since(row) -> float:
        seen = parse_utc(row["posted_at"])
        return seen.timestamp() if seen else 0.0

    @staticmethod
    def _keyed(d: StateDB, row):
        """The row with its key. A refused link needs a new one; it is saved
        before it is used."""
        if not row["submit_key"]:
            d.set_submission(int(row["id"]), expect=("ready",), match={"submit_key": ""}, submit_key=str(uuid.uuid4()))
            row = d.get_submission(int(row["id"]))
        return row

    def _later(self, d: StateDB, row, now: float, *, reason: str = NO_ANSWER) -> None:
        """Couldn't be tried at all: nothing was sent."""
        tries = int(row["attempts"] or 0) + 1
        if tries > len(AGAIN):
            self._apply(d, row, "give_up", status_reason=GAVE_UP)
            return
        self._say(d, row, reason, attempts=tries, next_attempt_at=now + max(60, AGAIN[tries - 1]))

    def _by_connection(self, d: StateDB, row, campaign, ref: str) -> None:
        self._apply(d, row, "send_start")
        try:
            got = cr.submit(d, self.data_dir, self.http, campaign=ref, url=row["post_url"], key=row["submit_key"],
                            now=self.clock())
        except cr.ApiError as e:
            self._refused(d, row, campaign, e)
            return
        self._went_in(d, row, got)

    def _went_in(self, d: StateDB, row, got: cr.Submission | None) -> None:
        now = self.clock()
        after = self._apply(d, row, "send_ok", status_reason="", next_attempt_at=now + (3600 if got else 60),
                            remote_id=got.id if got else "")
        if got is not None:
            self._judged(d, after, got)

    def _refused(self, d: StateDB, row, campaign, e: cr.ApiError) -> None:
        """What the site's answer means. The row is `sending`, and every way
        out of here writes it once."""
        now = self.clock()
        words = f": {e.detail}" if e.detail else ""
        if e.lost:
            tries = int(row["attempts"] or 0) + 1
            if tries > len(AGAIN):
                self._found_or(d, row, lambda: self._apply(d, row, "send_refused", status_reason=GAVE_UP, error=e.code),
                               lost=True)
                return
            self._apply(d, row, "send_retry", to="ready", attempts=tries, error=e.code, status_reason=NO_ANSWER,
                        next_attempt_at=now + max(AGAIN[tries - 1], e.retry_after))
        elif e.code == "rate_limited":
            self._apply(d, row, "rate_limited", next_attempt_at=now + (e.retry_after or 60), status_reason=NO_ANSWER)
        elif e.code == "signed_out":
            self._apply(d, row, "send_retry", to="ready", status_reason=SIGN_IN, next_attempt_at=now)
            self._signed_out(e.just_now)
        elif e.code == "insufficient_scope":
            self._apply(d, row, "send_retry", to="ready", status_reason=SIGN_IN_WRITE, next_attempt_at=now)
            self._signed_out(d.set_clipto_signin("api", "ended"))
        elif e.code == PARKED:
            self._park(d, row, campaign, words)
        elif e.code == "resource_missing":
            self._found_or(d, row, lambda: self._missing(d, row, campaign))
        elif e.code == "conflict":
            self._found_or(d, row, lambda: self._no(d, row, e.detail, words))
        else:
            self._no(d, row, e.detail, words)

    def _no(self, d: StateDB, row, detail: str, words: str) -> None:
        """Refused. Two reasons can pass, and get a new key every five minutes
        while the link is still in time; any other is final."""
        if _TOO_MANY.search(detail):
            self._soft(d, row, TOO_MANY, words)
        elif _NOT_LINKED.search(detail):
            self._soft(d, row, f"Link your {platform_label(row['platform'])} account on Content Rewards", "")
        else:
            self._apply(d, row, "send_refused", status_reason=REFUSED + words, submit_key="")

    def _soft(self, d: StateDB, row, reason: str, words: str) -> None:
        now = self.clock()
        if now + SOFT_WAIT_S > self._live_since(row) + IN_TIME_S:
            self._apply(d, row, "send_refused", status_reason=reason + words, submit_key="")
        else:
            self._apply(d, row, "send_retry", to="ready", status_reason=reason, submit_key="", attempts=0, error="",
                        next_attempt_at=now + SOFT_WAIT_S)

    def _missing(self, d: StateDB, row, campaign) -> None:
        """They know no such campaign, or can't see the post yet."""
        before = campaign["site_ref"]
        ref = self._ref(d, campaign, again=True)
        if ref and ref == before:
            self._soft(d, row, NOT_FOUND, "")
            return
        # Another id, or none any more: the next look sends it that way.
        self._apply(d, row, "send_retry", to="ready", submit_key="", attempts=0, error="", status_reason="",
                    next_attempt_at=self.clock() + (0 if ref is not None else 60))

    def _found_or(self, d: StateDB, row, otherwise, *, lost: bool = False) -> None:
        """Their own list first: the link may be in already. When the list
        can't be read, the same key is asked again later, and after a day of
        that the row says it may have gone in. `lost`: it was never answered,
        so a list that can't tell leaves that open too."""
        try:
            got = cr.find_submission(d, self.data_dir, self.http, row["post_url"], since=self._live_since(row),
                                     now=self.clock())
        except cr.ApiError as e:
            if e.code != "too_long":
                if e.code == "signed_out":
                    self._signed_out(e.just_now)
                tries = int(row["attempts"] or 0) + 1
                if tries > len(AGAIN):
                    self._maybe(d, row)
                    return
                self._apply(d, row, "send_retry", to="ready", next_attempt_at=self.clock() + AGAIN[tries - 1],
                            attempts=tries, status_reason=NO_ANSWER)
                return
            if lost:
                self._maybe(d, row)
                return
            got = None
        if got is not None:
            self._went_in(d, row, got)
        else:
            otherwise()

    def _park(self, d: StateDB, row, campaign, words: str) -> None:
        """They don't let this person submit there. Whether the campaign is
        over is on its page; server/clipto.py reads it when checked_at is 0.
        Written first: cut off after it, the same key brings us here again."""
        d.set_campaign(int(campaign["id"]), checked_at=0)
        self._apply(d, row, "send_retry", to="ready", error=PARKED, submit_key="", next_attempt_at=self.clock(),
                    status_reason=(CANT_JOIN + words))

    def _parked(self, d: StateDB, row, campaign, now: float) -> None:
        read = float(campaign["checked_at"] or 0) > 0 and not campaign["join_state"]
        if read or now - float(row["sending_started_at"] or 0) > PARKED_S:
            self._apply(d, row, "give_up", status_reason=row["status_reason"])

    # ---- the site's own form ----------------------------------------------------------------------------

    def _by_form(self, d: StateDB, row, campaign) -> None:
        from server.clipto_bridge import BrowserError

        now = self.clock()
        try:
            there = cr.find_submission(d, self.data_dir, self.http, row["post_url"], since=self._live_since(row), now=now)
        except cr.ApiError as e:
            if e.code == "signed_out":
                self._signed_out(e.just_now)
            if e.code != "too_long":
                self._later(d, row, now)
                return
            there = None        # as far as their list can be read, it isn't in; nothing was pressed yet
        bridge = self.bridge() if self.bridge is not None else None
        if there is None and bridge is None:
            self._later(d, row, now)
            return
        self._apply(d, row, "send_start")
        if there is not None:
            self._went_in(d, row, there)
            return
        try:
            said = bridge.call("submit_page", d.clipto_browser() or "chrome", wait=FORM_WAIT_S, uuid=campaign["site_id"],
                               name=campaign["name"], url=row["post_url"])
        except BrowserError as e:
            self._form_failed(d, row, campaign, e.reason)
            return
        state, text = said.get("state"), cr.plain(said.get("text"))
        if state == "in":
            self._went_in(d, row, None)
        elif state == "refused":
            self._found_or(d, row, lambda: self._no(d, row, text, f": {text}" if text else ""))
        else:
            self._was_it_pressed(d, row)

    def _form_failed(self, d: StateDB, row, campaign, reason: str) -> None:
        now = self.clock()
        if reason in ("gone", "ended"):
            self._park(d, row, campaign, "")
        elif reason in ("apply", "invite"):
            self._apply(d, row, "send_refused", status_reason=CANT_JOIN, submit_key="")
        elif reason == "signed_out":
            self._apply(d, row, "send_retry", to="ready", status_reason=SIGN_IN, next_attempt_at=now)
            if d.set_clipto_signin("site", "ended"):
                self._tell({"type": "clipto", "signed_out": "site"})
        elif reason == "busy":      # the browser is at another page: no try used up
            self._apply(d, row, "send_retry", to="ready", status_reason=NO_ANSWER, next_attempt_at=now + 60)
        elif reason in _FORM_LATER:
            tries = int(row["attempts"] or 0) + 1
            if tries > len(AGAIN):
                self._apply(d, row, "send_refused", status_reason=GAVE_UP, error=reason)
            else:
                self._apply(d, row, "send_retry", to="ready", attempts=tries, error=reason, status_reason=NO_ANSWER,
                            next_attempt_at=now + max(60, AGAIN[tries - 1]))
        else:
            self._was_it_pressed(d, row)        # timeout, crashed: it may have been pressed

    def _was_it_pressed(self, d: StateDB, row) -> None:
        """The form's answer was lost. Their list says whether it is in; when
        it doesn't, the row says so, and nothing is pressed again."""
        try:
            got = cr.find_submission(d, self.data_dir, self.http, row["post_url"], since=self._live_since(row),
                                     now=self.clock())
        except cr.ApiError as e:
            if e.code == "signed_out":
                self._signed_out(e.just_now)
            got = None
        if got is not None:
            self._went_in(d, row, got)
        else:
            self._maybe(d, row)

    def _maybe(self, d: StateDB, row) -> None:
        """Nobody can say. Their list is asked again later (_review)."""
        self._apply(d, row, "send_ambiguous", status_reason=MAYBE, next_attempt_at=self.clock() + 3600)

    def _signed_out(self, just_now: bool) -> None:
        """Said once for each time it ends; clipping and posting go on."""
        if just_now:
            self._tell({"type": "clipto", "signed_out": "api"})

    # ---- how the review went -------------------------------------------------------------------------------

    def _reviews_due(self, d: StateDB, vyro=()) -> list:
        now = self.clock()
        return [r for r in _without(vyro, d.site_submissions("awaiting_confirmation", "confirmed", "rejected"))
                if float(r["next_attempt_at"] or 0) <= now and r["sent_by"] != "user"
                and now - float(r["sending_started_at"] or 0) < REVIEW_DAYS * 86400][:REVIEWS_PER_LOOK]

    def _review(self, d: StateDB, row) -> None:
        now = self.clock()
        age = now - float(row["sending_started_at"] or 0)
        d.set_submission(int(row["id"]), expect=(row["status"],),
                         next_attempt_at=now + (3600 if age < 86400 else 6 * 3600))
        try:
            if row["remote_id"]:
                got = cr.get(d, self.data_dir, self.http, row["remote_id"], now=now)
            else:
                got = cr.find_submission(d, self.data_dir, self.http, row["post_url"], since=self._live_since(row), now=now)
        except cr.ApiError as e:
            if e.code == "signed_out":
                self._signed_out(e.just_now)
            return
        if got is None:
            return
        if not row["remote_id"]:
            d.set_submission(int(row["id"]), expect=(row["status"],), remote_id=got.id, sent_by="app", status_reason="")
            row = d.get_submission(int(row["id"]))
        self._judged(d, row, got)

    def _judged(self, d: StateDB, row, got: cr.Submission) -> None:
        if got.status == "approved" and row["status"] != "confirmed":
            self._apply(d, row, "review_ok", status_reason="", confirmation_note="")
        elif got.status == "rejected" and (row["status"] != "rejected" or row["confirmation_note"] != got.comment):
            if row["status"] == "rejected":
                d.set_submission(int(row["id"]), expect=("rejected",), confirmation_note=got.comment)
            else:
                self._apply(d, row, "review_no", status_reason="", confirmation_note=got.comment)
        elif got.status == "pending" and row["status"] != "awaiting_confirmation":
            self._apply(d, row, "review_open", status_reason="", confirmation_note="", confirmed_at="")

    # ---- the thread -------------------------------------------------------------------------------------------

    def run(self, db_path, every: float) -> None:
        d = StateDB(Path(db_path))
        try:
            while not self._stop.is_set():
                if not storage_hold.held():
                    try:
                        self.look(d)
                    except Exception as e:
                        print(f"  Clipto Mining: couldn't look at the links ({type(e).__name__}).")
                self._stop.wait(every)
        finally:
            d.close()


_lock = threading.Lock()
_running: tuple[Links, threading.Thread] | None = None


def start(db_path, data_dir, *, bridge=None, emit=None, http=None, every: float = EVERY_S) -> None:
    """Start the link thread; nothing happens when it runs already. `bridge`:
    a function that gives the engine's Bridge (app.state.clipto.bridge)."""
    global _running
    with _lock:
        if _running is not None and _running[1].is_alive():
            return
        links = Links(data_dir, bridge=bridge, emit=emit, http=http)
        thread = threading.Thread(target=links.run, args=(db_path, every), daemon=True, name="clipto-links")
        _running = (links, thread)
        thread.start()


def stop(wait: float = 5.0) -> None:
    """End it. A send on its way is finished by the next start."""
    global _running
    with _lock:
        running, _running = _running, None
    if running is not None:
        running[0]._stop.set()
        running[1].join(wait)


# ---- what the deciding thread asks for ----------------------------------------------------------------

#: A post that isn't out yet and still may go out by itself.
def _unsent(post) -> bool:
    return post["state"] in ("queued", "processing", "sending", "waiting_space") or \
        (post["state"] == "failed" and bool(post["retry_at"]))


_POST_STATES = ("queued", "processing", "sending", "waiting_space", "failed", "published")


def _item_links(d: StateDB, item, *statuses: str) -> list:
    ref = f"watch:{int(item['watch_id'])}/item:{int(item['id'])}"
    return [r for r in d.site_submissions(*statuses) if r["origin_ref"] == ref]


def cancel_links(d: StateDB, item_id: int, why: str) -> None:
    """The links of one video that didn't go in yet will not. One on its way
    at this moment is left to its answer."""
    item = d.get_watch_item(int(item_id))
    for row in _item_links(d, item, *PRE_SEND) if item is not None else []:
        try:
            statemachine.apply(d, int(row["id"]), "cancel", now=time.time(), status_reason=why)
        except statemachine.NotAllowed:
            continue


def take_off(d: StateDB, item_id: int, why: str) -> int:
    """Take one video's waiting campaign posts off the schedule, and cancel its links
    that didn't go in yet. Posts that are out, going out, or due within ten
    minutes stay. Returns how many couldn't be taken off yet: ask again."""
    from publish.errors import PostGone, PublishError
    from server import woopsocial_service as woop

    item = d.get_watch_item(int(item_id))
    if item is None:
        return 0
    cancel_links(d, item_id, why)
    left, soon = 0, posts.as_utc(None) + timedelta(minutes=KEEP_MINUTES)
    calls: dict[str, list] = {}
    for post in queue.campaign_posts(d, item, _POST_STATES):
        if post["state"] == "sending":
            left += 1           # nobody knows its number yet: the next pass takes it off
        elif post["state"] == "waiting_space" or (post["state"] == "failed" and post["retry_at"]):
            _drop(d, post, why)
        elif post["state"] == "queued" and post["request_id"] and post["provider"] == "woopsocial":
            calls.setdefault(post["request_id"], []).append(post)
    client = None
    for request_id, group in calls.items():
        whole = [p for p in d.publishes_for_request(request_id) if p["state"] not in ("skipped", "removed")]
        if any(p["state"] != "queued" or posts.due_time(p) <= soon for p in whole):
            continue            # out already, on its way, or too close to its time
        try:
            if client is None:
                client = woop.make_client(_data_dir(d))
            client.delete_post(request_id)
        except PostGone:
            pass                # somebody took it off before us
        except PublishError as e:
            if getattr(e, "status", 0) != 409:      # 409: it is going out at this moment
                left += len(group)
            continue
        for post in whole:
            _drop(d, post, why)
    return left


def _data_dir(d: StateDB) -> Path:
    """The folder the library is in, where the publisher's key is kept."""
    return Path(d.conn.execute("PRAGMA database_list").fetchone()["file"]).parent


def _drop(d: StateDB, post, why: str) -> None:
    d.drop_unsent_post(int(post["clip_id"]), post["platform"], state=post["state"], request_id=post["request_id"],
                       error=why)


def left(d: StateDB, watch_id: int) -> dict:
    """{"posts", "links"}: how many clips of this channel's campaign videos
    still have to go out, and how many links still have to go in."""
    clips: set[int] = set()
    links = 0
    for item in d.conn.execute("SELECT * FROM watch_items WHERE watch_id = ? AND clipto_campaign_id > 0 "
                               "AND clipto_state IN ('campaign', 'ended')", (int(watch_id),)).fetchall():
        clips |= {int(p["clip_id"]) for p in queue.campaign_posts(d, item, _POST_STATES) if _unsent(p)}
        for row in _item_links(d, item, *WAITING, "ready", "sending"):
            post = urls.provider_row(d, dict(row))
            if row["status"] in WAITING and (post is None or not (_unsent(post) or post["state"] == "published")):
                continue        # its post failed for good: no link will come
            links += 1
    return {"posts": len(clips), "links": links}
