"""Clipto Mining's routes (docs/API.md, "Clipto Mining").

This file only hands requests on. Nothing of Clipto Mining is imported before
one of its routes is used or a channel has it on, so an engine with every
switch off runs without it.

- /clipto/bridge/* is for the desktop app's main process only, guarded like
  the editor's bridge (server/editor_live_api.py): the bridge secret that
  process and the engine share, and no Origin header, so no web page can
  reach it.
- /clipto/callback is where the sign-in window comes back from Content
  Rewards. Its one-time `state` guards it.
- Everything else takes the desktop app's session header.
"""

from __future__ import annotations

import html
import os
import threading
import time
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from plugins import session
from server import editor_live_api


class PollIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    installed: dict = {}
    normal: str = ""
    blocked: dict = {}
    signin_open: bool = False
    hold: float = Field(default=20.0, ge=0, le=25)


class DoneIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    job: str
    ok: bool
    result: dict | None = None
    error: str | None = None


class SwitchIn(BaseModel):
    # None: leave it as it is.
    on: bool | None = None
    without: Literal["nothing", "normal"] | None = None
    # The person pressed "Turn on" in the box that says what it does by itself.
    agreed: bool = False


class SettingsIn(BaseModel):
    browser: Literal["chrome", "msedge"]


class TryIn(BaseModel):
    # None: the one the app uses.
    browser: Literal["chrome", "msedge"] | None = None


class SignInIn(TryIn):
    site: Literal["content_rewards", "vyro"] = "content_rewards"


class CampaignIn(BaseModel):
    campaign: str = Field(min_length=1, max_length=500)
    watch_id: int | None = Field(default=None, ge=1)


class Clipto:
    """What Clipto Mining keeps for as long as the engine runs, each part made
    when it is first needed."""

    def __init__(self, *, db=None, data_dir=None, broadcaster=None, app_version: str = "", llm=None, watcher=None):
        self._lock = threading.RLock()
        self._db, self._dir, self._broadcaster, self._version = db, data_dir, broadcaster, app_version
        self._llm, self._watcher = llm, watcher
        self._bridge = self._look = self._page = None
        self._started = time.time()
        self.runner = None      # the deciding thread (server/clipto.py), while there is work

    def stop(self) -> None:
        if self.runner is not None:
            self.runner.stop()

    @property
    def bridge(self):
        """The way to the background browser."""
        with self._lock:
            if self._bridge is None:
                from server.clipto_bridge import Bridge

                self._bridge = Bridge()
            return self._bridge

    @property
    def look(self):
        """The campaign lists, shared by the thread that decides and the page."""
        with self._lock:
            if self._look is None:
                from campaigns.lookup import Lookup, Web

                self._look = Lookup(Web(self._version))
            return self._look

    def page(self, port: int):
        with self._lock:
            if self._page is None:
                from server.clipto_page import Page

                self._page = Page(self._db, self._dir, bridge=self.bridge, look=self.look,
                                  broadcaster=self._broadcaster, port=port,
                                  wake=self._watcher.wake if self._watcher is not None else None,
                                  started=self._started)
            return self._page


def _came_back_page(message: str, ok: bool, onward: str) -> HTMLResponse:
    """What the sign-in window shows when it comes back. `onward`: the site
    itself, where the person sees whether it knows them too."""
    colour = "#22C55E" if ok else "#F87171"
    more, go = "", ""
    if onward:
        address = html.escape(onward, quote=True)
        go = f"<meta http-equiv='refresh' content='2;url={address}'>"
        more = ("<p>Now Content Rewards opens. If you aren't signed in there, sign in once more. "
                "Then close this window.</p>")
    return HTMLResponse(
        f"<!doctype html><html><head><meta charset='utf-8'><title>Clips Kitty</title>{go}</head>"
        "<body style='font-family:system-ui,sans-serif;background:#0B1220;color:#E5E7EB;"
        "display:flex;flex-direction:column;min-height:100vh;align-items:center;justify-content:center;margin:0'>"
        f"<p style='max-width:28rem;font-size:1.1rem;color:{colour}'>{html.escape(message)}</p>{more}</body></html>",
        status_code=200 if ok else 400)


def install(app: FastAPI, *, db=None, data_dir=None, session_secret: str = "", broadcaster=None, app_version: str = "",
            llm=None, watcher=None, bridge_secret: str | None = None) -> Clipto:
    """`llm`: a function that gives the app's chosen AI for work nobody
    watches, or None. `watcher`: the watched channels' thread."""
    clipto = Clipto(db=db, data_dir=data_dir, broadcaster=broadcaster, app_version=app_version, llm=llm, watcher=watcher)
    if watcher is not None:
        watcher.clipto = clipto
    secret = bridge_secret if bridge_secret is not None else os.environ.get(editor_live_api.ENV, "")
    guard = Depends(editor_live_api.bridge_guard(secret, "Clipto Mining needs the Clips Kitty desktop app."))

    def require_session(x_clips_kitty_session: str | None = Header(default=None)) -> None:
        if not session.matches(session_secret, x_clips_kitty_session):
            raise HTTPException(403, f"This needs the {session.HEADER} header. The desktop app sends it.")

    guarded = [Depends(require_session)]

    def page_of(request: Request):
        return clipto.page(request.url.port or 8765)

    class opened:
        """The library for one request, and a refusal as an answer."""

        def __enter__(self):
            self.d = db()
            return self.d

        def __exit__(self, kind, error, trace):
            self.d.close()
            if kind is not None:
                from server.clipto_page import Refused

                if issubclass(kind, Refused):
                    raise HTTPException(409, str(error)) from None

    def watch_of(d, watch_id: int):
        if (row := d.get_watch(watch_id)) is None:
            raise HTTPException(404, "no such watch")
        return row

    @app.post("/clipto/bridge/poll", dependencies=[guard])
    def bridge_poll(body: PollIn):
        """The desktop app: which browsers this PC has, and the next job for
        the one it runs (held up to 25 s when there is none)."""
        view = body.model_dump()
        return clipto.bridge.poll(view, hold=view.pop("hold"))

    @app.post("/clipto/bridge/done", dependencies=[guard])
    def bridge_done(body: DoneIn):
        """The desktop app: how a job ended."""
        return {"taken": clipto.bridge.done(body.model_dump())}

    @app.get("/clipto/status", dependencies=guarded)
    def get_status(request: Request, wait: float = 0, browser: Literal["", "chrome", "msedge"] = ""):
        """The browser and the sign-in, the same for every channel. `wait`:
        up to 5 s for the desktop app, right after the box opened. `browser`:
        as it would be with that one, which was only picked so far."""
        with opened() as d:
            return page_of(request).status(d, wait=max(0.0, min(5.0, wait)), picked=browser)

    @app.patch("/clipto/settings", dependencies=guarded)
    def patch_settings(body: SettingsIn, request: Request):
        """Which browser to use, Chrome or Edge."""
        page = page_of(request)
        with opened() as d:
            page.choose(d, body.browser)
            return page.status(d)

    @app.post("/clipto/try", dependencies=guarded)
    def try_browser(request: Request, body: TryIn | None = None):
        """Start the browser, or the one picked in the box, once without a
        window: {problem}, "" when it works."""
        with opened() as d:
            return {"problem": page_of(request).try_out(d, (body or TryIn()).browser or "")}

    @app.post("/clipto/sign-in", dependencies=guarded)
    def sign_in(request: Request, body: SignInIn | None = None):
        """Open a site's sign-in window, Content Rewards' without a body: at
        what is missing there. Another `browser` than the app's becomes the
        app's once the person is signed in in it."""
        page, body = page_of(request), body or SignInIn()
        with opened() as d:
            page.sign_in(d, body.site, body.browser or "")
            return page.status(d, picked=body.browser or "")

    @app.get("/clipto/callback", response_class=HTMLResponse)
    def callback(request: Request):
        """Where the sign-in window comes back from Content Rewards."""
        with opened() as d:
            done = page_of(request).came_back(d, dict(request.query_params))
        return _came_back_page(done.message, done.ok, done.next)

    @app.get("/clipto/campaigns", dependencies=guarded)
    def find_campaigns(request: Request, q: str = ""):
        """The open campaigns that fit what was typed: a name or a link."""
        with opened() as d:
            return page_of(request).search(d, q[:500])

    @app.post("/clipto/campaigns/add", dependencies=guarded)
    def add_campaign(body: CampaignIn, request: Request):
        """Sign up for one campaign: it is kept for its creator's channel."""
        with opened() as d:
            if body.watch_id is not None:
                watch_of(d, body.watch_id)
            return page_of(request).pick(d, body.campaign, body.watch_id)

    @app.get("/watches/{watch_id}/clipto", dependencies=guarded)
    def get_switch(watch_id: int, request: Request):
        """One channel's switch, and what became of its videos."""
        with opened() as d:
            return page_of(request).view(d, watch_of(d, watch_id))

    @app.put("/watches/{watch_id}/clipto", dependencies=guarded)
    def put_switch(watch_id: int, body: SwitchIn, request: Request):
        """Turn it on or off, and what to do when there is no campaign."""
        if body.on and not body.agreed:
            raise HTTPException(400, "Turning Clipto Mining on needs the person's OK.")
        page = page_of(request)
        with opened() as d:
            page.switch(d, watch_of(d, watch_id), on=body.on, without=body.without)
            return page.view(d, watch_of(d, watch_id))

    @app.post("/watches/{watch_id}/clipto/forget", dependencies=guarded)
    def forget_campaign(watch_id: int, body: CampaignIn, request: Request):
        """A campaign that was added by hand, taken back."""
        page = page_of(request)
        with opened() as d:
            page.forget(d, watch_of(d, watch_id), body.campaign)
            return page.view(d, watch_of(d, watch_id))

    @app.post("/watches/{watch_id}/clipto/stop", dependencies=guarded)
    def stop_these(watch_id: int, request: Request):
        """After it was turned off: what is left doesn't go out either."""
        page = page_of(request)
        with opened() as d:
            page.stop_these(d, watch_of(d, watch_id))
            return page.view(d, watch_of(d, watch_id))

    return clipto
