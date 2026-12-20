"""Settings > Advanced settings > Local server (LM Studio and others), #363:
the routes over llm/providers/local_server.py.

- GET    /ai/local-server          address, model, in use, key saved, last Tests
- PUT    /ai/local-server          save the address and/or the model
- PUT    /ai/local-server/key      save the optional key
- DELETE /ai/local-server/key      remove it
- GET    /ai/local-server/models   the models the server lists
- POST   /ai/local-server/test     the Test button
- POST   /ai/local-server/use      the "Use for clip picking and AI Chat" switch

Every route is internal (server/api_stability.py) and guarded like the voice
routes: the desktop app's session secret in the X-Clips-Kitty-Session header
and an Origin that is the app's own. They point the engine at a machine on
the person's network, so a web page must not reach them. The key is never in
any answer: only whether one is saved and its last four characters.

The engine makes every request to the server; the window never does.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from core.scrub import redact_secrets
from llm.providers import keys
from llm.providers import local_server as ls
from llm.providers.adapters import chat_completions
from llm.providers.base import LLMError
from llm.spec import LOCAL, LOCAL_SERVER, is_local, parse_spec
from plugins import session
from server.agent_box import local_server_changed, local_server_turned_on
from server.projects_api import local_origin

ENTER_KEY = "Enter the key, or leave it empty if your server doesn't ask for one."


class SettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: str | None = Field(default=None, max_length=300)
    model: str | None = Field(default=None, max_length=200)


class KeyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # No length limit: a refused field would be repeated back, key and all.
    api_key: str = ""


class TestIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(default="", max_length=200)


class UseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: bool


def chat_turn() -> tuple[list[dict], list[dict]]:
    """A real AI Chat turn for the Test: its own instructions and its whole
    tool list, which is what a short context length cuts."""
    from server.agent import _opening, box_tools, tool_specs
    from server.mcp import TOOLS

    return (_opening("Use the queue_status tool to check what's in my queue.", [], ""),
            tool_specs(box_tools(TOOLS, False)))


def _page_port() -> int:
    """The port the window's page comes from in development (Vite), or 0."""
    try:
        return urlsplit(os.environ.get("ELECTRON_RENDERER_URL") or "").port or 0
    except ValueError:
        return 0


def install(app, *, config: dict, db, data_dir, settings_path, session_secret: str, ai_status) -> None:
    """`ai_status()` is GET /ai's answer (server/ai_api.py), returned by the
    switch so the AI card and the Dashboard chip can follow at once."""
    data_path = Path(data_dir)

    def _own_ports(request: Request) -> None:
        ports = {request.url.port or 8765, _page_port()}
        try:
            from remote_render import settings as rr

            ports.add(int(rr.load(data_path).get("port") or 0))
        except Exception:
            pass
        ls.OWN_PORTS.update(p for p in ports if p)

    def guard(request: Request) -> None:
        if not session.matches(session_secret, request.headers.get(session.HEADER)):
            raise HTTPException(403, f"This needs the {session.HEADER} header. The desktop app sends it; a "
                                     f"script finds it in {session.path(data_path)}.")
        if not local_origin(request.headers.get("origin"), request.headers.get("host")):
            raise HTTPException(403, "The local server can only be set up from the Clips Kitty app on this PC.")
        _own_ports(request)

    guarded = [Depends(guard)]

    def in_use() -> bool:
        return parse_spec(config["llm"].get("backend") or "")[0] == LOCAL_SERVER

    def view() -> dict:
        saved = ls.load(data_path)
        return {
            "address": saved["address"],
            "default_address": ls.DEFAULT_ADDRESS,
            "model": saved["model"],
            "in_use": in_use(),
            "has_key": keys.has_key(data_path, LOCAL_SERVER),
            "key_tail": keys.key_tail(data_path, LOCAL_SERVER),
            "tested": saved["tested"],
            "privacy": ls.PRIVACY,
            "loopback": ls.on_this_pc(saved["address"]),
        }

    def _switch(spec_text: str) -> None:
        from llm.manager import switch_model

        config["llm"]["backend"] = switch_model(settings_path, spec_text)

    @app.get("/ai/local-server", dependencies=guarded)
    def local_server_view():
        return view()

    @app.put("/ai/local-server", dependencies=guarded)
    def local_server_save(body: SettingsIn):
        saved = ls.load(data_path)
        changes: dict = {}
        moved = False
        if body.address is not None:
            address = body.address.strip()
            if not address:
                raise HTTPException(400, ls.BAD_ADDRESS)
            try:
                ls.server_base(address)
            except ls.NotAllowed as e:
                raise HTTPException(400, ls.said_here(str(e))) from None
            changes["address"] = address
            if ls.server_id(address) != ls.server_id(saved["address"]):
                # Another server: the key was never meant for it, and the
                # Test results say nothing about its models. The key goes
                # first, so it can't reach the new address.
                keys.wipe_key(data_path, LOCAL_SERVER)
                changes["tested"] = {}
                moved = True
        if body.model is not None:
            model = body.model.strip()
            if model and not ls.valid_model(model):
                raise HTTPException(400, ls.BAD_MODEL_NAME)
            changes["model"] = model
            moved = moved or model != saved["model"]
        if changes.get("address", saved["address"]) != saved["address"] or \
                changes.get("model", saved["model"]) != saved["model"]:
            chat_completions.forget_format(LOCAL_SERVER)
        saved = ls.update(data_path, **changes)
        if moved and in_use():
            d = db()
            try:
                local_server_changed(d)
            finally:
                d.close()
        if in_use() and saved["model"] and f"{LOCAL_SERVER}/{saved['model']}" != config["llm"].get("backend"):
            _switch(f"{LOCAL_SERVER}/{saved['model']}")
        return view()

    @app.put("/ai/local-server/key", dependencies=guarded)
    def local_server_key(body: KeyIn):
        key = (body.api_key or "").strip()
        if not key:
            raise HTTPException(400, ENTER_KEY)
        keys.save_key(data_path, LOCAL_SERVER, key)
        return view()

    @app.delete("/ai/local-server/key", dependencies=guarded)
    def local_server_key_delete():
        keys.wipe_key(data_path, LOCAL_SERVER)
        return view()

    @app.get("/ai/local-server/models", dependencies=guarded)
    def local_server_models():
        key = keys.load_key(data_path, LOCAL_SERVER)
        try:
            target = ls.target_for(data_path)
        except ls.NotAllowed as e:
            raise HTTPException(400, ls.said_here(str(e))) from None
        if not ls.reachable(target):
            from llm.providers import http

            raise HTTPException(409, http.NOT_RUNNING_AT.format(where=target.where))
        try:
            listed, unusable = ls.listed_models(data_path, target, key)
        except LLMError as e:
            raise HTTPException(400, redact_secrets(ls.said_here(e.message))[:500]) from None
        saved = ls.load(data_path)
        tested, model = saved["tested"], saved["model"]
        # The address was changed, or the model was removed: said here. Never
        # another model picked for the person.
        gone = bool(model and listed and model not in {m.id for m in listed})
        notice = ls.MODEL_GONE.format(model=model) if gone else ls.BAD_NAMES if unusable and not listed else ""
        return {"notice": notice, "note": ls.SOME_BAD_NAMES if unusable and listed else "",
                "models": [{"id": m.id, "name": m.name or m.id, "tools": (tested.get(m.id) or {}).get("tools")}
                           for m in listed]}

    @app.post("/ai/local-server/test", dependencies=guarded)
    def local_server_test(body: TestIn):
        model = body.model.strip()
        if model and not ls.valid_model(model):
            raise HTTPException(400, ls.BAD_MODEL_NAME)
        used = parse_spec(config["llm"].get("backend") or "")[1] if in_use() else ""
        return ls.run_test(data_path, model, in_use=used, chat=chat_turn())

    def _usable(spec_text: str) -> bool:
        """Whether the backend that was in use before can still run: its key
        is still saved, its plan still signed in."""
        provider, model = parse_spec(spec_text)
        if not model or provider == LOCAL_SERVER:
            return False
        if provider == LOCAL:
            return True
        from llm.providers.catalog import get
        from llm.signin import catalog as signin

        if signin.is_signin(provider):
            plan = signin.get(provider, data_path)
            try:
                return bool(plan is not None and plan.available() and plan.status().get("signed_in"))
            except Exception:
                return False
        spec = get(provider)
        return spec is not None and keys.has_key(data_path, spec.id)

    @app.post("/ai/local-server/use", dependencies=guarded)
    def local_server_use(body: UseIn):
        from server.ai_api import LAST_LOCAL_FLAG

        saved = ls.load(data_path)
        current = config["llm"].get("backend") or ""
        if body.on:
            try:
                ls.server_base(saved["address"])
            except ls.NotAllowed as e:
                raise HTTPException(400, ls.said_here(str(e))) from None
            if not saved["model"]:
                raise HTTPException(400, ls.PICK_MODEL)
            if parse_spec(current)[0] != LOCAL_SERVER:
                ls.update(data_path, previous_backend=current)
                d = db()
                try:
                    if is_local(current):
                        d.set_flag(LAST_LOCAL_FLAG, parse_spec(current)[1])
                    local_server_turned_on(d)
                finally:
                    d.close()
            _switch(f"{LOCAL_SERVER}/{saved['model']}")
        elif in_use():
            previous = saved["previous_backend"]
            if _usable(previous):
                provider, model = parse_spec(previous)
                # Ollama's line is written as the bare tag, as the AI card does.
                _switch(model if provider == LOCAL else previous)
            else:
                from llm.manager import resolve_usable_model

                d = db()
                try:
                    tag = (d.get_flag(LAST_LOCAL_FLAG)
                           or resolve_usable_model(config["llm"].get("ollama_host", "http://localhost:11434"), "")
                           or "gemma:7b")
                finally:
                    d.close()
                _switch(tag)
        return {**ai_status(), "local_server_view": view()}
