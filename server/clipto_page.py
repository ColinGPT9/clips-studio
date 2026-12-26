"""Clipto Mining: what the Watched channels page shows and asks for.

The fold on each channel, the box that turns it on, signing in, choosing the
browser, and looking for a campaign by hand. Nothing here decides about a
video (server/clipto.py) or puts a link in (server/clipto_links.py): it reads
what they wrote down, and writes what the person chose.

Texts are English sentences the page puts through t(). No amount of money is
in any answer, and neither is anything of a sign-in but whether it holds.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path

from campaigns import content_rewards as cr
from campaigns import lookup, rules, sites
from campaigns.discord_oauth import PendingSignIns
from campaigns.model import json_field
from core.state import StateDB
from server import clipto_links
from server.clipto_bridge import BROWSERS, Bridge, BrowserError

NEEDS_APP = "Clipto Mining needs the Clips Kitty desktop app."
NO_BROWSER = "Chrome or Edge has to be installed."
BLOCKED = {"chrome": "This PC doesn't let apps use Chrome. Pick Edge.",
           "msedge": "This PC doesn't let apps use Edge. Pick Chrome."}
BLOCKED_ALL = "This PC doesn't let apps use a browser."
NOT_STARTED = "The browser didn't start. Try again."
NO_WOOP = "Connect WoopSocial first."
NO_PLACES = "Choose where this channel's clips go first, under Publishing."
NO_CLIPS = "Clipto Mining doesn't work with Twitch clips."
NO_FOLDER = "Clipto Mining works with channels, not with folders."
SIGN_IN_FIRST = "Sign in to Content Rewards or Vyro first."
SIGN_IN_VYRO = "Sign in to Vyro first, under Clipto Mining on a channel."
VYRO_TOO = "Vyro's show once you're signed in there."
CR_TOO = "Content Rewards' show once you're signed in there."
WAITS = "Links for Content Rewards wait until then."
UNSURE = "Clips Kitty can't tell whether you're signed in. If Vyro still asks you something, answer it, then close the window."
CANT_REACH = "Can't reach Content Rewards. Try again in a moment."

#: What stays the same while a sign-in window is open: how often it is looked at.
WINDOW_EVERY_S = 1.0
WINDOW_LONGEST_S = 3600.0
#: Where a channel can be watched, in the order a campaign's page is asked.
WATCHABLE = ("youtube", "twitch", "kick")
NEWEST = 20
#: A person who types a name or adds a campaign isn't answered from an older list.
NOW_S = 120.0

_IN = ("awaiting_confirmation", "confirmed", "rejected")


class Refused(Exception):
    """What the person asked for can't be done; `str()` is the sentence why."""


class Page:
    """One per engine. Every method is safe to call from any thread."""

    def __init__(self, db, data_dir, *, bridge: Bridge, look: lookup.Lookup, broadcaster, port: int, http=None,
                 wake=None, clock=time.time, sleep=time.sleep, started: float | None = None):
        self._db, self._dir, self._bridge, self._look = db, Path(data_dir), bridge, look
        self._broadcaster, self._port, self._http = broadcaster, int(port), http or cr.Http()
        self._wake, self._clock, self._sleep = wake or (lambda: None), clock, sleep
        self._pending = PendingSignIns()
        # When the engine started: a link that was going in before then was cut off.
        self._started = clock() if started is None else started
        self._lock = threading.Lock()
        self._works: dict[str, bool] = {}       # browser: whether it started here
        self._starting = threading.Lock()       # one first start of a browser is enough: the other waits for it
        self._said = ""          # why the last sign-in didn't take
        self._window: threading.Thread | None = None
        self._reading = threading.Lock()        # one letter's look at the lists serves the next letters
        self._viewing = threading.Lock()        # one channel's box after the other: see view()
        self._trouble: dict[tuple, tuple[float, str]] = {}
        self._closed = False    # the sign-in window was closed, and the site is looked at
        self._unsure = False    # Vyro's page said neither yes nor no after the window

    def tell(self) -> None:
        self._broadcaster.publish({"type": "clipto"})

    # ---- the browser ------------------------------------------------------------------

    def browser(self, d: StateDB, seen: dict | None = None) -> str:
        """The one to use: the person's choice, else their normal browser when
        that is Chrome or Edge, else Chrome, else Edge. '' when neither works
        here. A choice that was uninstalled since doesn't count."""
        kept, seen = d.clipto_browser(), seen or self._bridge.status()
        if kept and (seen["installed"][kept] or not any(seen["installed"].values())):
            return kept
        usable = [b for b in BROWSERS if seen["installed"][b] and not seen["blocked"][b]]
        return seen["normal"] if seen["normal"] in usable else (usable or [""])[0]

    def _browser_problem(self, browser: str, seen: dict) -> str:
        if not seen["here"]:
            return NEEDS_APP
        there = [b for b in BROWSERS if seen["installed"][b]]
        if not there:
            return NO_BROWSER
        shut = {b for b in there if seen["blocked"][b] or self._works.get(b) is False}
        if shut == set(there):
            return BLOCKED_ALL
        if browser in shut:
            return BLOCKED[browser]
        return "" if browser in there else NO_BROWSER

    def status(self, d: StateDB, *, wait: float = 0.0, picked: str = "") -> dict:
        """What is the same for every channel. `wait`: right after the box
        opened, how long the desktop app may take to say what it has.
        `picked`: as it would be with the browser picked there, which isn't
        the app's before the person is signed in in it."""
        if wait:
            self._bridge.wait_here(wait)
        seen = self._bridge.status()
        current, signin = self.browser(d, seen), d.clipto_signin()
        browser = picked or current
        if browser != current:
            signin["site"] = ""
            signin.pop("vyro", None)
        elif d.clipto_browser() not in ("", browser):
            signin["site"] = ""         # it was the other browser's
            if "vyro" in signin:
                signin["vyro"] = "ended"
        there = sites.signed_in(signin)
        ended = {sites.CONTENT_REWARDS: "ended" in (signin["site"], signin["api"]), sites.VYRO: signin.get("vyro") == "ended"}
        rows = [{"id": site, "name": name, "state": "ok" if site in there else "ended" if ended[site] else "",
                 "note": UNSURE if site == sites.VYRO and self._unsure and site not in there
                 else sites.about(site, WAITS) if ended[site] and there else ""} for site, name in sites.NAMES.items()]
        return {"here": seen["here"], "browser": browser, "browsers": [b for b in BROWSERS if seen["installed"][b]],
                "problem": self._browser_problem(browser, seen), "signin": signin,
                "sites": rows, "signed_in": bool(there),
                "signed_out": "ended" in signin.values(), "said": self._said if signin["api"] != "ok" else "",
                "window_open": seen["signin_open"] or self._waiting(), "checking": self._closed and self._waiting(),
                "accounts": self._accounts(d)}

    def _accounts(self, d: StateDB, watch_id: int = 0) -> list[str]:
        """What the person has to link on a site before links that wait can go
        in, a sentence each: of one channel, or of all of them."""
        return [r[0] for r in d.conn.execute(
            "SELECT DISTINCT s.status_reason FROM campaign_submissions s JOIN campaigns c ON c.id = s.campaign_id AND c.site != '' "
            "WHERE s.status = 'ready' AND s.status_reason LIKE 'Link your %' AND (? = 0 OR EXISTS (SELECT 1 FROM watch_items i "
            "WHERE i.watch_id = ? AND i.video_id = s.video_id AND i.clipto_campaign_id = s.campaign_id)) ORDER BY 1",
            (watch_id, watch_id))]

    def choose(self, d: StateDB, browser: str) -> None:
        """Another browser has a sign-in of its own; the connection stays."""
        if not self._use(d, browser):
            return
        threading.Thread(target=self._check_sites, daemon=True, name="clipto-check").start()
        self.tell()

    def _use(self, d: StateDB, browser: str) -> bool:
        """Keep this browser. True when it is another than before, which has
        a sign-in of its own."""
        moved = browser != (d.clipto_browser() or self.browser(d))
        d.set_clipto_browser(browser)
        if moved:
            d.set_clipto_signin("site", "")
            if d.clipto_signin().get("vyro") == "ok":
                d.set_clipto_signin("vyro", "ended")
        return moved

    def try_out(self, d: StateDB, browser: str = "") -> str:
        """Start the browser once, without a window, on a page of the app's
        own: '' or why it can't be used. Once per browser while the app runs."""
        browser = browser or self.browser(d)
        problem = self._browser_problem(browser, self._bridge.status())
        if problem:
            return problem
        with self._starting:
            if self._works.get(browser):
                return ""
            try:
                self._bridge.call("try", browser, wait=60)
            except BrowserError as e:
                if e.reason == "no_app":
                    return NEEDS_APP
                if e.reason == "no_browser":
                    return NO_BROWSER
                if e.reason == "blocked":
                    self._works[browser] = False
                    return self._browser_problem(browser, self._bridge.status())
                # The sign-in window is open: this browser runs, then.
                return "" if e.reason == "signin_open" else NOT_STARTED
            self._works[browser] = True
            return ""

    # ---- signing in -------------------------------------------------------------------

    def _waiting(self) -> bool:
        with self._lock:
            return self._window is not None and self._window.is_alive()

    def sign_in(self, d: StateDB, site: str = sites.CONTENT_REWARDS, browser: str = "") -> None:
        """Open the sign-in window of a site. On Content Rewards at what is
        missing: the connection first, whose last page goes on to the site,
        else the site alone. `browser`: another one than the app's becomes the
        app's once the person is signed in in it."""
        browser = browser or self.browser(d)
        if problem := self._browser_problem(browser, self._bridge.status()):
            raise Refused(problem)
        if self._waiting():
            raise Refused("Close the sign-in window to go on.")
        if browser == self.browser(d):
            self._use(d, browser)
        where = {"address": cr.site_url()} if site == sites.CONTENT_REWARDS else {"site": site}
        if site == sites.CONTENT_REWARDS:
            self._said = ""
            if d.clipto_signin()["api"] == "ok":
                # Both can have run out, and only the site's half shows before the
                # next link is due, when nobody may be there.
                cr.look(d, self._dir, self._http, now=self._clock())
        if site == sites.CONTENT_REWARDS and d.clipto_signin()["api"] != "ok":
            try:
                where["address"] = cr.start_sign_in(self._dir, self._http, self._pending, port=self._port, now=self._clock())
            except cr.ApiError as e:
                print(f"  Clipto Mining: signing in couldn't start: {e.code}")
                raise Refused(CANT_REACH) from None
        try:
            # A first start may be running, which takes a while on a busy PC. The press isn't lost to it.
            self._bridge.call("sign_in", browser, wait=180, **where)
        except BrowserError as e:
            raise Refused({"no_app": NEEDS_APP, "no_browser": NO_BROWSER, "blocked": BLOCKED_ALL,
                           "signin_open": "Close the sign-in window to go on."}.get(e.reason, NOT_STARTED)) from None
        with self._lock:
            self._closed = False
            self._window = threading.Thread(target=self._until_closed, args=(site, browser), daemon=True, name="clipto-sign-in")
            self._window.start()
        self.tell()

    def _until_closed(self, site: str, browser: str) -> None:
        """Wait until the person closed the window, then look at the site."""
        end = time.monotonic() + WINDOW_LONGEST_S
        # The desktop app says it with its next question, a moment after the job.
        self._sleep(WINDOW_EVERY_S * 2)
        while self._bridge.status()["signin_open"]:
            if time.monotonic() > end:
                return
            self._sleep(WINDOW_EVERY_S / 4)
        self._closed = True
        self.tell()
        self._check_site(site, browser)

    def _check_sites(self) -> None:
        """Another browser was picked: whether it knows the person already."""
        self._check_site(sites.CONTENT_REWARDS)
        d = self._db()
        try:
            vyro = "vyro" in d.clipto_signin()
        finally:
            d.close()
        if vyro:
            self._check_site(sites.VYRO)

    def _check_site(self, site: str, picked: str = "") -> None:
        d, vyro = self._db(), site == sites.VYRO
        try:
            for _ in range(3):
                browser = picked or self.browser(d)
                try:
                    with self._starting:
                        here = self._bridge.call("check_sign_in", browser, wait=120, **({"site": site} if vyro else {}))["signed_in"]
                        self._works[browser] = True
                        # Before the box's own try goes on, which reads it right after.
                        if vyro:
                            self._unsure = False
                        if browser != self.browser(d):      # picked in the box: the app's only when it is signed in there
                            if not here or not (vyro or d.clipto_signin()["api"] == "ok"):
                                return
                            self._use(d, browser)
                        if vyro:        # one that was there before has ended, and its links wait
                            d.set_clipto_signin("vyro", "ok" if here else "ended" if "vyro" in d.clipto_signin() else "")
                        else:
                            d.set_clipto_signin("site", "ok" if here else "")
                except BrowserError as e:
                    if e.reason not in ("offline", "timeout", "crashed", "busy"):
                        self._unsure = vyro and e.reason == "changed"
                        return
                    self._sleep(5)
                    continue
                return
        finally:
            d.close()
            self.tell()

    def came_back(self, d: StateDB, query: dict) -> cr.SignIn:
        """The sign-in window came back from Content Rewards."""
        done = cr.finish_sign_in(d, self._dir, self._http, self._pending, state=query.get("state") or "",
                                 code=query.get("code") or "", error=query.get("error") or "",
                                 iss=query.get("iss") or "", now=self._clock())
        if self._waiting():         # not one that somebody made up
            self._said = "" if done.ok else done.message
        self.tell()
        return done

    # ---- one channel ------------------------------------------------------------------

    def cannot(self, d: StateDB, watch) -> str:
        """Why this channel's switch can't go on, '' when it can."""
        from server import woopsocial_service as woop
        from server.automation import publish_settings

        if never := _never(watch):
            return never
        if not woop.is_enabled(d) or not woop.has_key(self._dir):
            return NO_WOOP
        return "" if publish_settings(watch).platforms else NO_PLACES

    def picked(self, d: StateDB, watch) -> list[dict]:
        links, out = json_field(watch["clipto_links"], []), []
        pages = {sites.campaign_uuid(r["address"]): r["name"] for r in d.clipto_pages() if r["site"] != sites.REACH} if links else {}
        for address in links:
            if uuid := sites.campaign_uuid(address):
                row = d.site_campaign(sites.site_of(uuid), uuid)
                out.append({"uuid": uuid, "address": address, "name": row["name"] if row else pages.get(uuid) or ""})
        return out

    def view(self, d: StateDB, watch) -> dict:
        """What a channel's box shows. The page asks for all channels at once,
        and in a big library ten readings side by side take five times as
        long as one after the other: their threads wait for each other at
        every row."""
        with self._viewing:
            return {"on": watch["clipto"] == "on", "without": watch["clipto_without"], "links": self.picked(d, watch),
                    "left": clipto_links.left(d, watch["id"]) if watch["clipto_stopping"] else {"posts": 0, "links": 0},
                    "in": d.conn.execute(
                        "SELECT COUNT(*) FROM campaign_submissions s JOIN watch_items i ON i.video_id = s.video_id "
                        "AND i.clipto_campaign_id = s.campaign_id WHERE i.watch_id = ? AND s.status IN (?, ?, ?) "
                        "AND NOT (s.status = 'awaiting_confirmation' AND s.status_reason != '')",      # nobody can say yet
                        (watch["id"], *_IN)).fetchone()[0],
                    "accounts": self._accounts(d, watch["id"]),
                    "cannot": self.cannot(d, watch), "doing": self.doing(d, watch), "happened": self.happened(d, watch["id"])}

    def doing(self, d: StateDB, watch) -> dict:
        from server import clipto

        return clipto.doing(d, watch, self._clock(), self._bridge)

    def happened(self, d: StateDB, watch_id: int) -> list[dict]:
        """The newest things that became of this channel's videos."""
        from server import clipto

        out = []

        def add(at: float, what: str, campaign: str = "", address: str = "", detail: str = "", **more) -> None:
            out.append({"at": at, "what": what, "campaign": campaign, "address": address, "detail": detail, **more})

        for c in d.conn.execute("SELECT * FROM campaigns c WHERE site != '' AND id IN (SELECT i.clipto_campaign_id "
                                "FROM watch_items i WHERE i.watch_id = ?)", (watch_id,)):
            address = sites.campaign_address(c["site_id"])
            if c["join_state"] == "joined":
                add(json_field(c["facts"], {}).get("joined_at") or _at(c["created_at"]), "joined", c["name"], address)
            if c["ended_at"]:
                add(_at(c["ended_at"]), "ended", c["name"], address)
        for i in d.conn.execute("SELECT i.*, c.name, c.site_id FROM watch_items i LEFT JOIN campaigns c "
                                "ON c.id = i.clipto_campaign_id AND c.site != '' WHERE i.watch_id = ? "
                                "AND (i.clipto_state = 'skipped' OR i.clipto_state IN ('ended', 'normal') AND i.clipto_note != '')", (watch_id,)):
            if i["clipto_state"] == "ended" and i["clipto_note"] == clipto.ENDED:
                continue        # the campaign's own line says it
            add(_at(i["updated_at"]), "normal" if i["clipto_state"] == "normal" else "skipped", i["name"] or "", sites.campaign_address(i["site_id"]) if i["site_id"] else "",
                i["clipto_note"] or i["reason"], title=i["title"], url=i["url"])
        for s in d.conn.execute("SELECT s.*, c.name, c.site_id, c.facts, i.title FROM campaign_submissions s "
                                "JOIN campaigns c ON c.id = s.campaign_id AND c.site != '' JOIN watch_items i "
                                "ON i.video_id = s.video_id AND i.clipto_campaign_id = s.campaign_id "
                                "WHERE i.watch_id = ? AND (s.status IN (?, ?, ?, 'failed') "
                                "OR (s.status = 'ready' AND s.status_reason != '') "
                                "OR (s.status = 'sending' AND s.sending_started_at IS NOT NULL))", (watch_id, *_IN)):
            address = sites.campaign_address(s["site_id"])
            post = {"platform": s["platform"], "url": s["post_url"], "title": s["title"]}
            if s["status"] == "sending":
                began = float(s["sending_started_at"])
                lost = began < max(self._started, self._clock() - clipto_links.CUT_OFF_S)       # the app closed, or nobody saw how it ended
                add(began, "checks" if lost else "sends", s["name"], address, **post)
                continue
            if s["status"] in ("failed", "ready"):
                # "ready": it is tried again, and the person may be able to help in time.
                if s["status"] == "ready" and s["status_reason"].startswith("Link your "):
                    post["again"] = float(s["next_attempt_at"] or 0)
                add(_at(s["updated_at"]), "failed" if s["status"] == "failed" else "waits", s["name"], address,
                    s["status_reason"], **post)
                continue
            if s["status"] == "awaiting_confirmation" and s["status_reason"]:
                # It was pressed and nobody can say whether it went in. The person can look.
                add(_at(s["sent_at"]) or _at(s["updated_at"]), "unsure", s["name"], address, s["status_reason"], **post)
                continue
            add(_at(s["sent_at"]) or _at(s["updated_at"]), "in", s["name"], address, **post)
            if s["status"] == "confirmed":
                add(_at(s["confirmed_at"]) or _at(s["updated_at"]), "approved", s["name"], address, **post)
            elif s["status"] == "rejected":
                add(_at(s["updated_at"]), "refused", s["name"], address, s["confirmation_note"], **post)
        return sorted(out, key=lambda e: e["at"], reverse=True)[:NEWEST]

    # ---- the switch -------------------------------------------------------------------

    def switch(self, d: StateDB, watch, *, on: bool | None, without: str | None) -> None:
        """On, off, or what to do when there is no campaign."""
        from server import automation

        if without is not None:
            d.set_watch(watch["id"], clipto_without=without)
        if on and watch["clipto"] != "on":
            if problem := self.cannot(d, watch) or self.try_out(d):
                raise Refused(problem)
            if not self.status(d)["signed_in"]:
                raise Refused(SIGN_IN_FIRST)
            d.set_clipto_browser(self.browser(d))
            # The one OK is all it takes, also on a new install, where nothing
            # is watched yet. The box says that other channels start with it.
            d.set_watch(watch["id"], clipto="on", clipto_stopping=0, enabled=1)
            if not automation.is_enabled(d):
                d.set_flag(automation.ENABLED_KEY, "1")
        elif on is False:
            from server import clipto

            clipto.switch_off(d, watch)
        self._wake()
        self.tell()

    def stop_these(self, d: StateDB, watch) -> None:
        """After it was turned off: the posts and links that are left."""
        from server import clipto

        clipto.stop_these(d, watch)
        self._wake()
        self.tell()

    # ---- by campaign ------------------------------------------------------------------

    def search(self, d: StateDB, text: str) -> dict:
        """The open campaigns that fit what was typed. Reads the short lists
        when they are over an hour old: the person opened the window for it.
        Something was typed: over two minutes, as a campaign may be new."""
        if text.strip():
            trouble = self._fresh(d, lookup.SHORT)
        else:
            with self._reading:     # the first letters wait for this reading instead of starting their own
                trouble = self._look.refresh(d, only=lookup.SHORT)
        known = [n for r in d.conn.execute("SELECT display_name, aliases FROM creators")
                 for n in (r["display_name"], *json_field(r["aliases"], []))]
        found = self._look.search(d, text.strip(), known=known)
        signin = d.clipto_signin()
        for one in found:
            no_vyro = one["site"] == sites.VYRO and signin.get("vyro") != "ok"
            one["reason"] = SIGN_IN_VYRO if no_vyro else rules.REASONS.get(one["reason"], "")
        site = sites.CONTENT_REWARDS if sites.CONTENT_REWARDS in sites.used(signin) else sites.VYRO
        missing = CR_TOO if site == sites.VYRO else "" if sites.VYRO in sites.used(signin) else VYRO_TOO
        return {"campaigns": found, "problem": sites.about(site, CANT_REACH) if trouble != "complete" and not found else "",
                "more": "" if found else missing}

    def _fresh(self, d: StateDB, only: tuple) -> str:
        """Bring these lists up to now. After trouble with a site only what is
        over an hour old is asked for, not every list again at every letter:
        the lists there are answer."""
        with self._reading:
            at, trouble = self._trouble.get(only, (0.0, ""))
            if 0 <= self._clock() - at < NOW_S:
                said = self._look.refresh(d, only=only)
                return trouble if said == "complete" else said
            said = self._look.refresh(d, only=only, older=NOW_S)
            if said != "complete":
                self._trouble[only] = self._clock(), said
            return said

    def pick(self, d: StateDB, campaign: str, watch_id: int | None = None) -> dict:
        """Keep a campaign for its creator's channel, before all others.

        {"watch_id"} when it is kept; {"channel": {platform, channel}} when the
        channel on its page isn't watched yet, {"channel": None} when the page
        names none: the page adds the channel and asks again with its id."""
        uuid = _uuid(campaign)
        if not uuid:
            raise Refused("That isn't a campaign on Content Rewards or Vyro.")
        watch = d.get_watch(watch_id) if watch_id else None
        if watch and (never := _never(watch)):
            raise Refused(never)
        one = lookup.Found(uuid)
        try:
            if sites.site_of(uuid) == sites.VYRO:
                self._read_vyro(d, one)
            else:
                address = self._look.reach_address(d, uuid)
                try:
                    self._look.read(one, address, fresh=True)
                except lookup.Unreachable as e:
                    if e.why == "gone":
                        raise
                    self._look.read(one, address)       # as it was within the hour
        except lookup.Unreachable as e:
            raise Refused("This campaign isn't open." if e.why == "gone"
                          else sites.about(sites.site_of(uuid), CANT_REACH)) from None
        # Nowhere to post yet is said when the switch goes on, not held against the campaign.
        places = (_places(watch) if watch else None) or sites.PLATFORMS.values()
        can, why = rules.can_join(one.campaign, one.reach, places, self._clock())
        if can != "yes":
            raise Refused("This campaign is over." if why == "none" else rules.REASONS.get(why, CANT_REACH))
        links = [link for text in [*one.campaign.rules, *one.campaign.content] for link in sites.channels(text)] + (one.reach.links if one.reach else [])
        watch = watch or self._whose(d, one)
        if watch is None:
            there = next((link for place in WATCHABLE for link in links if link.startswith(place + ":")), "")
            platform, _, channel = there.partition(":")
            return {"channel": {"platform": platform, "channel": channel} if there else None, "name": one.name}
        kept = [a for a in json_field(watch["clipto_links"], []) if sites.campaign_uuid(a) != uuid]
        d.set_watch(watch["id"], clipto_links=json.dumps([sites.campaign_address(uuid), *kept]))
        row = d.site_campaign(sites.site_of(uuid), uuid)
        if row is not None and row["join_state"] == "refused":
            from server import clipto

            clipto.look_again(d, row)
        self.tell()
        return {"watch_id": watch["id"], "name": one.name}

    def _read_vyro(self, d: StateDB, one: lookup.Found) -> None:
        """A Vyro campaign's brief is only there for somebody signed in."""
        if d.clipto_signin().get("vyro") != "ok":
            raise Refused(SIGN_IN_VYRO)
        self._fresh(d, ("vyro",))

        def inside(uuid: str, name: str) -> dict:
            try:
                return self._bridge.call("read", self.browser(d), wait=60, site=sites.VYRO, uuid=uuid, name=name)
            except BrowserError as e:
                if e.reason == "signed_out":
                    d.set_clipto_signin("vyro", "ended")
                    self.tell()
                    raise Refused(SIGN_IN_VYRO) from None
                if e.reason in ("ended", "gone"):
                    raise lookup.Unreachable("gone") from None
                raise Refused({"region": rules.REASONS["region"], "changed": "The campaign's page looks different.",
                               "no_app": NEEDS_APP, "signin_open": "Close the sign-in window to go on."}.get(
                                   e.reason, sites.about(sites.VYRO, CANT_REACH))) from None

        listed = {sites.campaign_uuid(r["address"]): r for r in d.clipto_pages(sites.VYRO)}
        self._look.read_brief(one, listed.get(one.uuid), inside)

    def _whose(self, d: StateDB, one: lookup.Found):
        """The watched channel this campaign is about, by the same rules a
        video is decided by, or None."""
        from campaigns import match

        for watch in d.list_watches():
            if watch["platform"] not in WATCHABLE:
                continue
            who = self._look.who(d, watch)
            if match.decide(who, one.campaign, one.reach).sure == "yes":
                return watch
        return None

    def forget(self, d: StateDB, watch, campaign: str) -> None:
        """A campaign the person picked, taken back."""
        uuid = _uuid(campaign)
        kept = [a for a in json_field(watch["clipto_links"], []) if sites.campaign_uuid(a) != uuid]
        d.set_watch(watch["id"], clipto_links=json.dumps(kept))
        self.tell()


def _at(stamp: str) -> float:
    """A saved time in seconds. One without a zone is this PC's own clock,
    as core/state.py writes updated_at."""
    try:
        return datetime.fromisoformat(str(stamp or "").replace("Z", "+00:00")).timestamp()
    except (ValueError, OSError):
        return 0.0


def _uuid(campaign: str) -> str:
    """A campaign's id from its address or the id alone, or ''."""
    return sites.campaign_uuid(campaign) or sites.campaign_uuid(sites.campaign_address(campaign))


def _never(watch) -> str:
    """Why this kind of watch can't have Clipto Mining at all, or ''."""
    from server import folders

    if folders.is_folder(watch):
        return NO_FOLDER
    return "" if watch["platform"] in WATCHABLE else NO_CLIPS


def _places(watch) -> list[str]:
    from server.automation import publish_settings

    return publish_settings(watch).platforms
