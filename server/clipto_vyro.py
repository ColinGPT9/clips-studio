"""Clipto Mining: putting links into Vyro, and how many it takes.

Part of the link thread (server/clipto_links.py), loaded once there is a Vyro
campaign. Vyro has no connection for apps, so everything goes through the
background browser: its form for a link, and the person's own list of posts
for what became of it.

A link never goes in twice. The row says `sending` before the form is opened.
When nobody saw how that ended, the person's list decides: there = in; not
there in two whole lists, ten minutes apart = one more try, once; anything
else = never again, and the row says so. What the form answers is only a hint,
so also after a limit or a missing account the same link goes in once more only
when a list read since then doesn't show it.

One look uses the browser at most once, and not while a link for Content
Rewards is about to be due: those have half an hour, Vyro's have no hurry.
"""

from __future__ import annotations

from pathlib import Path

from campaigns import content_rewards as cr
from campaigns import queue, sites, urls, vyro
from campaigns.model import json_field, platform_label
from server import clipto_links as cl
from server import posts
from server.clipto_bridge import BrowserError

A_DAY = 5                       # links from one account into one campaign in 24 hours
FIRST = 3                       # into one campaign, until one of them is approved
DAY_S = 86400.0
APPROVAL_S = 6 * 3600.0         # how often a link that waits for an approval is looked at
ROOM_S = 7 * DAY_S              # and how long it waits
APART_S = 600.0                 # how long after the press, and between two lists, "not there" counts
UNSEEN_S = DAY_S                # a list that can't be read is asked for this long
CANT_OPEN = (600, 1800, 3600)   # a link Vyro can't open yet
ACCOUNT = (1800, 3600, 7200, *(3 * 3600.0,) * 15)      # an account to link: two days, from when it was first missing
LATER = (60, 300, 1800, *(3600,) * 24)      # a page that couldn't be used: nothing was pressed

#: `error` of a row, while its list is asked.
ONCE, SECOND, ALREADY = "not_there_once", "second_try", "already"
#: And of one whose form was sent and that waits to be sent again: the list is
#: read first. What is left of it after that.
ASK, ASK_SECOND = "ask_first", "second_try_ask_first"
ASK_FIRST = {ASK: "", ASK_SECOND: SECOND}

FULL = "Vyro takes no more of your clips until one is approved."
FULL_TODAY = "Vyro takes 5 links a day from each account."
FULL_OTHER = "Vyro takes no more links from you for now"
REFUSED = "Vyro refused this link"
CLOSED = "The campaign takes no more posts"
NEEDS_FILE = "Vyro wants the clip's file, and it was changed or deleted since."
CANT_READ = "Vyro can't open this link"
NO_ANSWER = "Vyro's page couldn't be used. Trying again."
GAVE_UP = "Vyro's page couldn't be used for a day"
MAYBE = "Check Vyro: it may have gone in"
NOT_LISTED = "Check Vyro: it isn't in your list"
NO_SIGN_IN = "Nobody signed in to Vyro again in time"

_ON_ITS_WAY = (*cl.WAITING, "ready")
_WENT = ("sending", "awaiting_confirmation", "confirmed", "rejected")
_STATES = {"approved": "approved", "refused": "rejected", "waiting": "pending"}
_BEST = ("approved", "waiting", "refused")      # of two entries for one link


def campaigns_of(d) -> set[int]:
    return {int(r["id"]) for r in d.conn.execute("SELECT id FROM campaigns WHERE site = ?", (sites.VYRO,))}


def title(d, campaign) -> str:
    """What the campaign is called on Vyro's list now: titles change."""
    address = sites.campaign_address(campaign["site_id"])
    return next((r["name"] for r in d.clipto_pages(sites.VYRO) if r["address"] == address and r["name"]), campaign["name"])


def needs_list(d, now: float) -> bool:
    """Whether a link is about to go in or be looked up: its campaign is
    found on the page by the title Vyro's list gives it."""
    ours = campaigns_of(d)
    return bool(ours) and any(r["campaign_id"] in ours for r in (
        *d.site_submissions(*_ON_ITS_WAY, "sending"), *d.site_submissions_to_review(now, cl.REVIEW_DAYS)))


def hurry(d, now: float, *, form: bool = False) -> bool:
    """Whether a link for Content Rewards is due, or will be within five
    minutes. `form`: only one that needs the browser too."""
    signin, ours = d.clipto_signin(), campaigns_of(d)
    if signin["api"] != "ok":
        return False
    for row in d.site_submissions(*(("ready",) if form else (*_ON_ITS_WAY, "sending"))):
        if row["campaign_id"] in ours or row["error"] == cl.PARKED or (
                row["method"] == cl.FORM and signin["site"] == "ended") or (form and row["method"] != cl.FORM):
            continue
        due = cl.Links._live_since(row)
        if row["status"] in cl.WAITING:
            if (post := urls.provider_row(d, dict(row))) is None:
                continue
            due = posts.due_time(post).timestamp()
        if due - 300 <= now < due + 28 * 60:
            return True
    return False


# ---- how many links Vyro takes --------------------------------------------------------------


def _room(d, campaign, now: float, places, *, account: str = "", going: bool = True, item_id: int = 0) -> tuple[int, int, float]:
    """(how many links the first-clips limit leaves, how many a day each
    place still has, when to look again). `going`: what is on its way counts
    too, and one for each other video that has no post yet."""
    cid = int(campaign["id"])
    rows = d.conn.execute("SELECT s.* FROM campaign_submissions s JOIN campaigns c ON c.id = s.campaign_id WHERE c.site = ? "
                          f"AND s.status IN ({','.join('?' * len((*_WENT, *_ON_ITS_WAY)))})",
                          (sites.VYRO, *_WENT, *_ON_ITS_WAY)).fetchall()
    rows = [r for r in rows if going or r["status"] in _WENT]
    here = [r for r in rows if r["campaign_id"] == cid]
    taken = json_field(campaign["platforms"], [])
    places = [p for p in places if p in taken] or list(places)
    more: list[str] = []        # the place of each post that has no row yet; elsewhere it never gets one
    videos = 0
    if going:
        more = [p["platform"] for p in d.conn.execute(
            "SELECT p.platform FROM clip_publishes p WHERE p.campaign_id = ? AND p.state IN ('queued', 'processing', 'published', "
            "'sending', 'waiting_space') AND NOT EXISTS (SELECT 1 FROM campaign_submissions s WHERE s.campaign_id = p.campaign_id "
            "AND s.video_id = p.video_id AND s.start_s = p.start_s AND s.end_s = p.end_s AND s.platform = p.platform)", (cid,))
                if p["platform"] in taken]
        videos = sum(1 for i in d.clipto_items("campaign") if i["clipto_campaign_id"] == cid and i["id"] != item_id
                     and i["state"] in ("waiting", "queued") and i["publish_state"] in ("", "publishing")
                     and not queue.campaign_posts(d, i, cl._POST_STATES))

    day, oldest = A_DAY, now
    for place in places:
        times = [float(r["sending_started_at"]) if r["status"] in _WENT else now for r in here if r["platform"] == place
                 and (not account or not r["account"] or r["account"].casefold() == account.casefold())]
        times = sorted(t for t in times if now - DAY_S < t)
        left = A_DAY - len(times) - more.count(place) - videos
        if left < day:
            day, oldest = left, times[0] if times else now
    approved = {r["campaign_id"] for r in rows if r["status"] == "confirmed"}
    first = 10 ** 6
    if len(approved) < 2:
        if cid not in approved:
            first = FIRST - len(here) - len(more) - videos
        if not approved and sum(r["status"] == "rejected" for r in rows) >= FIRST:
            first = min(first, 1 - sum(r["status"] not in ("confirmed", "rejected") for r in rows) - len(more) - videos)
    return first, day, now + APPROVAL_S if first <= 0 else max(now + 60, oldest + DAY_S)


def clips(d, campaign, now: float, places, item_id: int = 0) -> tuple[int, str]:
    """How many clips of one more video this campaign takes now, or why none.
    Each goes to every place of the channel, and each post is a link of its own."""
    first, day, _again = _room(d, campaign, now, places, item_id=item_id)
    if first <= 0 or day <= 0:
        return 0, FULL if first <= 0 else FULL_TODAY
    taken = [p for p in places if p in json_field(campaign["platforms"], [])]
    return min(day, max(1, first // max(1, len(taken)))), ""


def room_in(d, campaign, now: float, places, item_id: int = 0) -> float:
    """In how many seconds a day's five links leave room for one more video,
    0 when that can't be told: links that aren't in yet have no time."""
    first, day, again = _room(d, campaign, now, places, item_id=item_id)
    return again - now if first > 0 and day == 0 and again < now + DAY_S else 0.0


# ---- one look --------------------------------------------------------------------------------


def look(links: cl.Links, d, ours: set[int]) -> None:
    """Vyro's part of one look, after everything of Content Rewards'."""
    turn = _Turn(links, d)
    for what, do, rows in (("settle a link on Vyro", turn.settle, lambda: d.site_submissions("sending")),
                           ("put a link into Vyro", turn.send, lambda: d.site_submissions("ready")),
                           ("ask about a review on Vyro", turn.review, lambda: d.site_submissions_to_review(turn.now, cl.REVIEW_DAYS))):
        links._each(what, do, [r for r in rows() if r["campaign_id"] in ours], d)


def _reviewed(row, now: float) -> bool:
    """Whether this one's review is asked about now."""
    return (row["status"] in _WENT[1:] and row["sent_by"] != "user" and float(row["next_attempt_at"] or 0) <= now
            and now - float(row["sending_started_at"] or 0) < cl.REVIEW_DAYS * DAY_S)


class _Turn:
    def __init__(self, links: cl.Links, d):
        self.links, self.d, self.now = links, d, links.clock()
        self.free = not hurry(d, self.now)      # the browser is used once a look
        self.signed_in = d.clipto_signin().get("vyro") == "ok"

    def _call(self, job: str, campaign, **args) -> dict:
        self.free = False
        bridge = self.links.bridge() if self.links.bridge is not None else None
        if bridge is None:
            raise BrowserError("no_app")
        try:
            return bridge.call(job, self.d.clipto_browser() or "chrome", site=sites.VYRO, uuid=campaign["site_id"],
                               name=title(self.d, campaign), **args)
        except BrowserError as e:
            if e.reason == "signed_out":
                self.signed_in = False
                if self.d.set_clipto_signin("vyro", "ended"):
                    self.links._tell({"type": "clipto", "signed_out": "vyro"})
            raise

    # ---- the form ------------------------------------------------------------------------------

    def send(self, row) -> None:
        d, links, now = self.d, self.links, self.now
        campaign = d.get_campaign(int(row["campaign_id"]))
        if over := links._over(campaign):
            links._apply(d, row, "cancel", status_reason=over)
            return
        if cl.LONGEST_WAIT_S < float(row["next_attempt_at"] or 0) - now > ROOM_S:       # the PC's clock was ahead then
            d.set_submission(int(row["id"]), expect=("ready",), next_attempt_at=now)
            return
        if not self.signed_in:
            # It waits two days from when that began: until `next_attempt_at`.
            if row["status_reason"] != cl.SIGN_IN:
                links._say(d, row, cl.SIGN_IN, next_attempt_at=now + cl.SIGNED_OUT_S)
            elif float(row["next_attempt_at"] or 0) <= now:
                if row["error"] in ASK_FIRST:
                    self._maybe(row)
                else:
                    links._apply(d, row, "give_up", status_reason=NO_SIGN_IN)
            return
        if row["status_reason"] == cl.SIGN_IN:
            links._say(d, row, "", next_attempt_at=now)
            row = d.get_submission(int(row["id"]))
        if float(row["next_attempt_at"] or 0) > now:
            return
        age = now - links._live_since(row)
        if row["platform"] in json_field(campaign["facts"], {}).get("not_on", ()):
            links._apply(d, row, "give_up", status_reason=f"{REFUSED}: Platform not in this campaign")
            return
        account = self._account(row)
        first, day, again = _room(d, campaign, now, [row["platform"]], account=account, going=False)
        if first <= 0 or day <= 0:
            full = FULL if first <= 0 else FULL_TODAY
            # With every switch off nobody asks for an approval any more.
            if age > ROOM_S or (first <= 0 and not d.clipto_on()):
                links._apply(d, row, "give_up", status_reason=full)
            else:
                links._say(d, row, full, next_attempt_at=again)
            return
        if not self.free:
            return
        if row["error"] in ASK_FIRST:
            if self._since(row) > ROOM_S:       # its list can't be read, and it may be in it
                self._maybe(row)
            else:
                with cl.on_its_way(row, "looks_next"):
                    self._list(row)
            return
        before = links._keyed(d, row)
        with cl.on_its_way(row, "looks_next"):
            links._apply(d, before, "send_start")
            try:
                said = self._call("submit_page", campaign, url=row["post_url"], platform=row["platform"], account=account,
                                  file=self._file(row))
            except BrowserError as e:
                self._not_pressed(before, e.reason)
                return
            self._answered(before, campaign, said.get("state"), cr.plain(said.get("text")), age, said.get("pressed") is not False)

    def _account(self, row) -> str:
        """The account a clip went out from, when only one did."""
        post = urls.provider_row(self.d, dict(row))
        name = row["account"] or (post["account_label"] if post is not None else "") or ""
        return "" if "," in name else name

    def _file(self, row) -> str:
        """The clip's own file, or '' when it isn't the one that was posted
        any more: Vyro compares the two. '' too for one on a network drive:
        the browser is only given files of this PC."""
        clip, post = self.d.get_clip(int(row["clip_id"] or 0)), urls.provider_row(self.d, dict(row))
        path = Path(clip["path"]) if clip is not None and clip["path"] else None
        made = queue._local(post["created_at"]) if post is not None else None
        try:
            same = path is not None and path.suffix.lower() == ".mp4" and made is not None \
                and path.stat().st_mtime <= made.timestamp() + 1
            full = str(path.resolve()) if same else ""
        except OSError:
            return ""
        return "" if full.startswith("\\\\") else full

    def _back(self, before, reason: str, after: float, **fields) -> None:
        """Nothing went in: the same link again later."""
        self.links._apply(self.d, before, "send_retry", to="ready", status_reason=reason,
                          next_attempt_at=self.links.clock() + after, **fields)

    def _no(self, before, reason: str) -> None:
        self.links._apply(self.d, before, "send_refused", status_reason=reason, submit_key="")

    def _again(self, before, reason: str, waits, last: str, **fields) -> None:
        tries = int(before["attempts"] or 0) if before["status_reason"] == reason else 0
        if tries >= len(waits):
            self._no(before, last)
        else:
            self._back(before, reason, waits[tries], attempts=tries + 1, **fields)

    def _not_pressed(self, before, why: str) -> None:
        if why in ("timeout", "crashed"):
            return      # it may have been: the row stays `sending`, and the list decides
        if why in ("ended", "gone", "region"):
            self._no(before, CLOSED)
        elif why == "busy":
            self._back(before, before["status_reason"], 60)
        elif why == "signed_out":
            self._back(before, cl.SIGN_IN, cl.SIGNED_OUT_S)
        else:
            self._again(before, NO_ANSWER, LATER, GAVE_UP)

    def _answered(self, before, campaign, state: str, text: str, age: float, pressed: bool) -> None:
        d, links, words = self.d, self.links, f": {text}" if text else ""
        asks = {"error": ASK_SECOND if before["error"] == SECOND else ASK} if pressed else {}
        if state == "in":
            links._apply(d, before, "send_ok", status_reason="", next_attempt_at=links.clock() + 3600)
        elif state == "already":
            d.set_submission(int(before["id"]), expect=("sending",), error=ALREADY, status_reason=REFUSED + words)
        elif state == "refused":
            if vyro.NOT_ON.search(text):
                facts = json_field(campaign["facts"], {})
                facts["not_on"] = sorted({*facts.get("not_on", ()), before["platform"]})
                d.set_campaign(int(campaign["id"]), facts=facts,
                               platforms=[p for p in json_field(campaign["platforms"], []) if p not in facts["not_on"]])
            self._no(before, REFUSED + words)
        elif state == "account":
            why = f"Link your {platform_label(before['platform'])} account on Vyro"
            self._again(before, why, ACCOUNT, why, **asks)
        elif state == "limit":
            # Their own count: a campaign can have a limit of its own.
            if age > ROOM_S or (not d.clipto_on() and (age > DAY_S or "approved" in text.lower())):
                self._no(before, FULL_OTHER + words)
            else:
                self._back(before, FULL_OTHER + words, APPROVAL_S, **asks)
        elif state == "again":
            self._again(before, CANT_READ, CANT_OPEN, CANT_READ + words, **asks)
        elif state == "closed":
            self._no(before, CLOSED)
        elif state == "needs_file":
            self._no(before, NEEDS_FILE)
        # Anything else: nobody saw how it ended. It stays `sending`.

    # ---- the person's own list ---------------------------------------------------------------------

    def settle(self, row) -> None:
        """A link whose form was pressed, or may have been."""
        row = self.d.get_submission(int(row["id"]))
        if row["status"] != "sending" or 0 < float(row["next_attempt_at"] or 0) - self.now <= APART_S:
            return
        if self._since(row) > UNSEEN_S:
            self._maybe(row)
        elif self.signed_in and self.free:
            with cl.on_its_way(row, "looks_next"):
                self._list(row)

    def review(self, row) -> None:
        if self.free and self.signed_in and self.d.clipto_on() and _reviewed(self.d.get_submission(int(row["id"])), self.now):
            self._list(row)

    def _since(self, row) -> float:
        """Seconds since the press. A time still to come: the clock was set back."""
        since = self.links.clock() - float(row["sending_started_at"] or 0)
        return since if since >= 0 else APART_S

    def _list(self, row) -> None:
        """One reading, for every link of that campaign."""
        d, campaign = self.d, self.d.get_campaign(int(row["campaign_id"]))
        rows = [r for r in d.site_submissions(*_WENT, "ready") if r["campaign_id"] == campaign["id"] and r["sent_by"] != "user"
                and r["post_url"] and (r["status"] != "ready" or r["error"] in ASK_FIRST)]
        try:
            said = self._call("links", campaign)
        except BrowserError as e:
            for one in rows:
                due = one["status"] == "sending" or (one["status"] == "ready" and float(one["next_attempt_at"] or 0) <= self.now)
                wait = 60 if e.reason == "busy" else APART_S if due else 3600
                if due or _reviewed(one, self.now):
                    self._set(one, next_attempt_at=self.links.clock() + wait)
            return
        entries = sorted(said.get("posts") or (), key=lambda p: _BEST.index(p.get("state")) if p.get("state") in _BEST else len(_BEST))
        there = {cr.post_key(p.get("url")): p for p in reversed(entries)}
        # "Not there" may lead to a second press, so the list has to be whole:
        # with every link in it that it showed before, and not empty when one
        # of ours is in.
        whole = bool(said.get("complete")) and "" not in there and all(r["remote_id"] in there for r in rows if r["remote_id"]) \
            and (bool(there) or not any(r["sent_by"] == "app" and self._since(r) >= APART_S for r in rows))
        empty = bool(said.get("complete")) and not there        # enough to say so, never to press
        for one in rows:
            key = cr.post_key(one["post_url"])
            self.links._each("read a link's review", lambda r, key=key: self._there(r, key, there[key]) if key in there
                             else self._not_there(r, whole and bool(key), empty and bool(key)), [one], d)

    def _set(self, row, **fields) -> None:
        self.d.set_submission(int(row["id"]), expect=(row["status"],), **fields)

    def _next(self, row) -> float:
        return self.links.clock() + (APPROVAL_S if self._since(row) < 3 * DAY_S else DAY_S)

    def _there(self, row, key: str, post: dict) -> None:
        d, links = self.d, self.links
        if row["status"] == "ready":        # it was in all along; nothing is pressed
            self._set(row, next_attempt_at=0)
            row = links._apply(d, links._keyed(d, row), "send_start")
        if row["status"] == "sending":
            row = links._apply(d, row, "send_ok", status_reason="", remote_id=key, next_attempt_at=links.clock() + 3600)
        else:
            if row["status_reason"]:
                links._tell({"type": "clipto"})
            self._set(row, remote_id=key, sent_by="app", status_reason="", error="", next_attempt_at=self._next(row))
            row = d.get_submission(int(row["id"]))
        if state := _STATES.get(post.get("state")):
            links._judged(d, row, cr.Submission(key, row["post_url"], state, cr.plain(post.get("note")), 0.0))
            if state == "approved" and row["status"] != "confirmed":
                self._more_room()

    def _more_room(self) -> None:
        """An approval makes room: what waited for one is looked at now."""
        ours = campaigns_of(self.d)
        for row in self.d.site_submissions("ready"):
            if row["campaign_id"] in ours and row["status_reason"].startswith((FULL, FULL_OTHER)):
                self._set(row, next_attempt_at=self.links.clock())

    def _not_there(self, row, whole: bool, empty: bool) -> None:
        links, now = self.links, self.links.clock()
        if row["status"] == "ready":
            if whole and self._since(row) >= APART_S:
                self._set(row, error=ASK_FIRST[row["error"]])       # it may go in again
            elif float(row["next_attempt_at"] or 0) <= now:
                self._set(row, next_attempt_at=now + (3600 if self._since(row) >= APART_S else APART_S))
        elif row["status"] != "sending":
            fields = {"next_attempt_at": self._next(row)}
            if (whole or empty) and row["sent_by"] == "app" and not row["remote_id"] and self._since(row) >= APART_S:
                if row["error"] == ONCE and row["status_reason"] != NOT_LISTED:
                    fields["status_reason"] = NOT_LISTED
                    links._tell({"type": "clipto"})
                fields["error"] = ONCE
            self._set(row, **fields)
        elif self._since(row) < APART_S:
            self._set(row, next_attempt_at=min(now + APART_S, float(row["sending_started_at"] or 0) + APART_S))
        elif not whole or row["error"] == SECOND:
            self._maybe(row)
        elif row["error"] == ALREADY:
            links._apply(self.d, row, "send_refused", status_reason=row["status_reason"], submit_key="", error="")
        elif row["error"] == ONCE:
            # One more try, and it is written down before it is made.
            links._apply(self.d, row, "send_retry", to="ready", error=SECOND, status_reason="", attempts=0, next_attempt_at=now)
        else:
            self._set(row, error=ONCE, next_attempt_at=now + APART_S)

    def _maybe(self, row) -> None:
        """Nobody can say, and nothing is pressed again. Later lists may."""
        if row["status"] == "ready":        # it waited for its next try
            row = self.links._apply(self.d, self.links._keyed(self.d, row), "send_start")
        self.links._apply(self.d, row, "send_ambiguous", status_reason=MAYBE, next_attempt_at=self.links.clock() + 3600)
