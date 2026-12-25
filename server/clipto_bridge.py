"""Clipto Mining: the engine's end of the way to the background browser.

The browser lives in the desktop app (ui/src/main/campaignBrowser.ts). It
fetches work with a long poll and brings back each answer, the way live edits
do (kitty_editor/live.py). One job is in flight at a time, and an answer that
comes after its time is dropped: whoever asked has moved on, and finds out on
the page what was done.

The engine decides, this only carries. A job names a campaign by its id, never
by an address (the sign-in page is the one exception, and the desktop app
checks it). Nothing here says anything about a page: the log gets the job, how
long it took and how it ended.
"""

from __future__ import annotations

import secrets
import threading
import time

HOLD_S = 20.0
# The desktop app asked within this long: a long poll, and a job in between.
SEEN_S = 45.0
# How long over its limit a job's answer is waited for.
GRACE_S = 25.0

# The jobs and how long each may take, as campaignBrowser.ts LIMITS has them;
# `<job>_<site>` where one site needs its own.
LIMITS = {"try": 40, "sign_in": 60, "check_sign_in": 75, "read": 75, "join": 90, "submit_page": 90,
          "submit_page_vyro": 240, "links": 75}
# The site of a job that names none.
SITE = "content_rewards"
BROWSERS = ("chrome", "msedge")
# After a robot check a campaign is left alone for an hour: by then the person
# may have joined it themselves, as the line about it says, and with "Post
# normally" the video waits only two. When a second campaign has one within
# the hour, its whole site rests, for longer.
REST_S = 3600.0
ALL_REST_S = 6 * 3600.0
NEAR_S = 3600.0

# What the browser answers when it did not do a job.
REASONS = frozenset({
    "signed_out",    # the site doesn't know the person any more
    "robot_check",   # a robot check, or the site refused a program (403, 429)
    "changed",       # the page isn't what it should be; nothing more was pressed
    "gone",          # no such campaign
    "ended",         # paused or over
    "region",        # not open where the person lives
    "apply",         # it wants an application
    "invite",        # by invitation only
    "offline",       # the site can't be reached
    "timeout",       # took longer than its limit
    "no_browser",    # that browser isn't on this PC
    "blocked",       # this PC doesn't allow it
    "signin_open",   # the sign-in window is still open
    "crashed",       # the browser stopped in the middle
    "not_allowed",   # the desktop app refused the job itself
})


class BrowserError(Exception):
    """A job that was not done. `reason` is one of REASONS, "no_app" (the
    desktop app isn't asking for work), "busy" (another job runs) or
    "resting" (not asked, because of a robot check before)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Bridge:
    """One per engine (server/clipto_api.py). Thread-safe."""

    def __init__(self, clock=time.monotonic):
        self._cv = threading.Condition()
        self._clock = clock
        self._one = threading.Lock()
        self._seen_at: float | None = None
        self._view: dict = {}
        self._waiting: dict | None = None    # the job the desktop app has not fetched yet
        self._current = ""                   # the job whose answer is waited for
        self._answer: dict | None = None
        # For each site: a campaign ('' = none), and when it had a robot check.
        self._checks: dict[str, dict[str, float]] = {}
        self._rest_until: dict[str, float] = {}     # a whole site

    # ---- the desktop app's side ---------------------------------------------------------------

    def poll(self, view: dict, hold: float = HOLD_S) -> dict:
        """What the PC has, and the job to do: at once when there is one,
        else after up to `hold` seconds."""
        with self._cv:
            self._view = view
            self._seen_at = self._clock()
            self._cv.notify_all()
            end = self._clock() + max(0.0, hold)
            while self._waiting is None and self._clock() < end:
                self._cv.wait(timeout=min(1.0, max(0.0, end - self._clock())))
            job, self._waiting = self._waiting, None
            self._seen_at = self._clock()
            return {"job": job}

    def done(self, body: dict) -> bool:
        """The answer to a job. False when nobody waits for it any more."""
        with self._cv:
            self._seen_at = self._clock()
            if not self._current or body.get("job") != self._current or self._answer is not None:
                return False
            self._answer = body
            self._cv.notify_all()
            return True

    # ---- the engine's side ----------------------------------------------------------------------

    def _here(self) -> bool:
        # While it does a job it doesn't ask for the next one, and a slow page takes longer than SEEN_S.
        at_work = bool(self._current) and self._waiting is None and self._answer is None
        return self._seen_at is not None and (at_work or self._clock() - self._seen_at <= SEEN_S)

    def status(self) -> dict:
        """What the desktop app last said about this PC: {here, installed,
        normal, blocked, signin_open}."""
        with self._cv:
            view = self._view if self._here() else {}
            return {"here": self._here(),
                    "installed": {b: bool((view.get("installed") or {}).get(b)) for b in BROWSERS},
                    "blocked": {b: bool((view.get("blocked") or {}).get(b)) for b in BROWSERS},
                    "normal": view.get("normal") if view.get("normal") in BROWSERS else "",
                    "signin_open": bool(view.get("signin_open"))}

    def wait_here(self, seconds: float) -> bool:
        """Whether the desktop app asks for work within `seconds`: right after
        the switch-on box opens it takes a moment."""
        with self._cv:
            return self._cv.wait_for(self._here, timeout=seconds)

    def call(self, name: str, browser: str, /, *, wait: float = 0.0, **args) -> dict:
        """One job, done by the desktop app, and its result. Raises
        BrowserError. `wait`: how long another job may hold this one up.
        `site` among the args says whose job it is; Content Rewards' without."""
        if name not in LIMITS or name.endswith("_vyro") or browser not in BROWSERS:
            raise ValueError(f"no such job: {name} in {browser}")
        if not self._one.acquire(timeout=max(0.0, wait)):
            raise BrowserError("busy")
        started = self._clock()
        outcome, about, site = "ok", args.get("uuid", ""), args.get("site", SITE)
        try:
            if name not in ("try", "sign_in") and self._rests(site, about):
                raise BrowserError("resting")
            done = self._run(name, browser, args)
            if name == "sign_in":           # a person is there: they can answer one
                self._checks.pop(site, None)
                self._rest_until.pop(site, None)
            return done
        except BrowserError as e:
            outcome = e.reason
            if e.reason == "robot_check":
                self._checked(site, about)
            raise
        finally:
            self._one.release()
            print(f"  Clipto Mining: {name}: {outcome} ({self._clock() - started:.0f} s)")

    def _rests(self, site: str, uuid: str) -> bool:
        return self.rest_left(site, uuid) > 0

    def rest_left(self, site: str, uuid: str) -> float:
        """For how many more seconds this campaign isn't asked about after a
        robot check, its own or its whole site's; 0 when it is."""
        now, checks = self._clock(), self._checks.get(site, {})
        own = checks[uuid] + REST_S - now if uuid in checks else 0.0
        return max(0.0, own, self._rest_until.get(site, now) - now)

    def _checked(self, site: str, uuid: str) -> None:
        """A robot check: never answered, never tried around. One site's say
        nothing about another's."""
        now, checks = self._clock(), self._checks.setdefault(site, {})
        if any(other != uuid and now - at < NEAR_S for other, at in checks.items()):
            self._rest_until[site] = now + ALL_REST_S
        checks[uuid] = now

    def _run(self, name: str, browser: str, args: dict) -> dict:
        with self._cv:
            if not self._here():
                raise BrowserError("no_app")
            # Not a number that starts over with the engine: an answer to the
            # last engine's job must never fit one of this engine's.
            job = secrets.token_hex(8)
            limit = LIMITS.get(f"{name}_{args.get('site', SITE)}", LIMITS[name])
            self._current, self._answer = job, None
            self._waiting = {"job": job, "name": name, "browser": browser, "args": args, "limit_s": limit}
            self._cv.notify_all()
            fetched = self._cv.wait_for(lambda: self._answer is not None, timeout=limit + GRACE_S)
            answer, self._answer, self._current, self._waiting = self._answer, None, "", None
        if not fetched or answer is None:
            raise BrowserError("timeout")
        if answer.get("ok") is True and isinstance(answer.get("result"), dict):
            return answer["result"]
        reason = answer.get("error")
        raise BrowserError(reason if reason in REASONS else "changed")
