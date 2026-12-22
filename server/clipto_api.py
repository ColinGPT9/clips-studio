"""Clipto Mining's routes (docs/API.md, "Clipto Mining").

This file only hands requests on. Nothing of Clipto Mining is imported before
one of its routes is used, so an engine with every switch off runs without it.

/clipto/bridge/* is for the desktop app's main process only, guarded like the
editor's bridge (server/editor_live_api.py): the bridge secret that process
and the engine share, and no Origin header, so no web page can reach it.
"""

from __future__ import annotations

import os
import threading

from fastapi import Depends, FastAPI
from pydantic import BaseModel, ConfigDict, Field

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


class Clipto:
    """What Clipto Mining keeps for as long as the engine runs."""

    def __init__(self):
        self._lock = threading.Lock()
        self._bridge = None

    @property
    def bridge(self):
        """The way to the background browser, made when first used."""
        with self._lock:
            if self._bridge is None:
                from server.clipto_bridge import Bridge

                self._bridge = Bridge()
            return self._bridge


def install(app: FastAPI, *, bridge_secret: str | None = None) -> Clipto:
    clipto = Clipto()
    secret = bridge_secret if bridge_secret is not None else os.environ.get(editor_live_api.ENV, "")
    guard = Depends(editor_live_api.bridge_guard(secret, "Clipto Mining needs the Clips Kitty desktop app."))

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

    return clipto
