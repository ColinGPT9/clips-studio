"""Live edits on the project Clips Kitty Editor shows (editor suite step KL):
the bridge between the engine and the desktop app's main process, and the
routes the app's own page uses. The work is in kitty_editor/live.py and
kitty_editor/ops.py; the contract is docs/editor-suite/api/k2-editor.md
("Live edits").

Two kinds of caller, two guards:

- the bridge routes (/editor/live/bridge/*) are for the main process only:
  the bridge secret in X-Clips-Kitty-Bridge (CLIPS_KITTY_BRIDGE_SECRET, made
  by the main process at each start, never written anywhere), and no Origin
  header at all, so a web page can never reach them. Without the secret
  they are off, and so are live edits: every change then closes and reopens
  the editor as before. The engine never holds the editor's own token
  (decision ED26): only the main process talks to the editor;
- the others take the desktop session, like every editor route
  (server/kitty_editor_api.py).

Every route is internal (server/api_stability.py).
"""

from __future__ import annotations

import hmac
import os

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from kitty_editor import live, registry
from plugins import session
from server.projects_api import local_origin

HEADER = "X-Clips-Kitty-Bridge"
ENV = "CLIPS_KITTY_BRIDGE_SECRET"
HOLD_S = live.HOLD_S
NOT_LIVE = "The editor isn't showing this project with live edits."


class PollIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    shown: dict | None = None
    live: bool = False
    hold: float = HOLD_S
    # "Connect AI apps" (step K6): the switch as main last heard it, and what
    # it did with it (host.set_outside's answer).
    ai_apps: bool | None = None
    outside: dict | None = None


class DoneIn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    job: str
    ok: bool
    result: dict | None = None
    error: dict | None = None


class ToolIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str
    arguments: dict = {}


class ApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    commands: list[dict]
    rev: int | None = None


def refusal(e: Exception) -> HTTPException:
    """A live refusal as the routes answer it: 409 with the reason and the
    plain sentence (the app words it again with t())."""
    if isinstance(e, live.NotShown):
        return HTTPException(409, {"reason": "not_live", "message": NOT_LIVE})
    if isinstance(e, live.Refused):
        detail = {"reason": e.code, "message": str(e)}
        if e.rev is not None:
            detail["rev"] = e.rev
        return HTTPException(409, detail)
    raise e


def install(app, *, data_dir, session_secret: str, bridge_secret: str | None = None) -> live.Bridge | None:
    """The live routes, and the engine's one Bridge (None when there is no
    bridge secret: live edits are off)."""
    secret = bridge_secret if bridge_secret is not None else os.environ.get(ENV, "")
    bridge = live.Bridge() if secret else None

    def guard_bridge(request: Request) -> None:
        if not secret or bridge is None:
            raise HTTPException(404, "Live edits are off.")
        if request.headers.get("origin") is not None:
            raise HTTPException(403, "Only the Clips Kitty app itself can use this.")
        given = request.headers.get(HEADER) or ""
        if not hmac.compare_digest(given.encode("utf-8"), secret.encode("utf-8")):
            raise HTTPException(403, "Only the Clips Kitty app itself can use this.")

    def guard(request: Request) -> None:
        if not session.matches(session_secret, request.headers.get(session.HEADER)):
            raise HTTPException(403, f"This needs the {session.HEADER} header. The desktop app sends it; a "
                                     f"script finds it in {session.path(data_dir)}.")
        if not local_origin(request.headers.get("origin"), request.headers.get("host")):
            raise HTTPException(403, "The editor can only be used from the Clips Kitty app on this PC.")

    def known(project_id: str) -> None:
        if not registry.is_id(project_id):
            raise HTTPException(404, "There is no such project.")
        try:
            registry.load(data_dir, project_id)
        except registry.NotFound as e:
            raise HTTPException(404, "There is no such project.") from e

    @app.post("/editor/live/bridge/poll", dependencies=[Depends(guard_bridge)])
    def bridge_poll(body: PollIn):
        """The main process: what its editor shows, and the jobs for it (held
        up to 25 s when there are none)."""
        return bridge.poll(body.model_dump(), hold=min(max(body.hold, 0.0), live.HOLD_S))

    @app.post("/editor/live/bridge/done", dependencies=[Depends(guard_bridge)])
    def bridge_done(body: DoneIn):
        """The main process: the editor's answer to a job."""
        return {"taken": bridge.done(body.model_dump())}

    @app.post("/editor/live/shown/tool", dependencies=[Depends(guard)])
    def live_tool(body: ToolIn):
        """One of AI Chat's editor tools (server/editor_tools.py, step K6) on
        the project the editor shows: the same code AI Chat runs, for the
        app's own checks. Never another project."""
        from server import editor_tools

        text, changed = editor_tools.run_tool(bridge, data_dir, body.tool, body.arguments)
        return {"ok": not text.startswith("Not done"), "changed": changed, "text": text}

    @app.get("/editor/live/{project_id}", dependencies=[Depends(guard)])
    def live_state(project_id: str):
        """Whether a change to this project goes into the editor live now, and
        why not when it doesn't: "off" (no bridge), "not_polling" (the
        desktop app's editor isn't running), "no_live_editor" (an editor
        without live edits), "not_shown" (another project or none)."""
        known(project_id)
        if bridge is None:
            return {"live": False, "reason": "off"}
        state = bridge.status()
        if not state["seen"]:
            return {"live": False, "reason": "not_polling"}
        if not state.get("live"):
            return {"live": False, "reason": "no_live_editor"}
        if not bridge.shown(project_id):
            return {"live": False, "reason": "not_shown"}
        return {"live": True, "reason": ""}

    @app.post("/editor/live/{project_id}/read", dependencies=[Depends(guard)])
    def live_read(project_id: str, document: int = 0):
        """The shown project's revision and playhead, and its document with
        unsaved edits when ?document=1."""
        known(project_id)
        try:
            snap = bridge.read(project_id, live.project_dir(data_dir, project_id), document=bool(document)) \
                if live.shown(bridge, project_id) else None
        except (live.NotShown, live.Refused) as e:
            raise refusal(e) from e
        if snap is None:
            raise refusal(live.NotShown(project_id))
        out = {"rev": snap.rev, "playhead": snap.playhead, "selection": snap.selection, "ui_micros": snap.ui_micros}
        if document:
            out["document"] = snap.document
        return out

    @app.post("/editor/live/{project_id}/apply", dependencies=[Depends(guard)])
    def live_apply(project_id: str, body: ApplyIn):
        """Concat commands from the allow-list, as ONE undo step in the
        editor (kittyPatch is never taken here). With `rev`, refused as a
        conflict when the editor has moved on since."""
        known(project_id)
        try:
            done = live.act(bridge, data_dir, project_id, body.commands, rev=body.rev, kind="panel")
        except (live.NotShown, live.Refused) as e:
            raise refusal(e) from e
        return {"rev_before": done.rev_before, "rev_after": done.rev_after, "created_id": done.created_id}

    return bridge
