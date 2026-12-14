"""Settings > AI > "Connect AI apps" (editor suite step K6): the person's OWN
AI apps on this PC (Claude Code, Claude Desktop, Codex, any app that starts
MCP servers) work with Clips Kitty.

Two MCP servers, started by those apps themselves:

- Clips Kitty's own (`api.exe mcp`, or `python main.py mcp` in a source
  checkout): the clip-level tools of server/mcp.py, the documented loopback
  API. Works whenever Clips Kitty is open, as it always has;
- Clips Kitty Editor's (`clips-kitty-editor.exe --mcp window`): Concat's own
  MCP, editing the project open on the Editor page. Only while the switch
  "Let AI apps edit the open project" is on (OFF by default): main hears the
  switch from the live bridge's poll (kitty_editor/live.py) and tells the
  editor (host.set_outside); with it off the editor serves nothing to
  outside apps and `--mcp window` says the window is not serving the API.

Clips Kitty never installs, signs in to or bundles another app: the card
only shows lines to copy. Nothing here counts or records anything.

Routes take the desktop session, like every editor route (internal).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from plugins import session
from server.projects_api import local_origin

FLAG = "editor_ai_apps"
KITTY = "clips-kitty"
EDITOR = "clips-kitty-editor"
DEFAULT_PORT = 8765
REASONS = ("serving", "no_project", "old_editor", "taken", "failed", "off")


class SwitchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: bool


def servers(*, port: int = DEFAULT_PORT, frozen: bool | None = None, executable: str | None = None,
            editor: str | None = None, repo: Path | None = None) -> dict:
    """The two servers as {name: {"command", "args", "env"}}: paths from the
    real install (sys.executable, core.binaries.editor_exe), never typed in.
    The editor's is left out when no editor is installed."""
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    executable = executable or sys.executable
    if editor is None:
        from core.binaries import editor_exe

        editor = editor_exe() or ""
    repo = repo or Path(__file__).resolve().parents[1]
    kitty = {"command": executable, "args": ["mcp"] if frozen else [str(repo / "main.py"), "mcp"], "env": {}}
    if int(port) != DEFAULT_PORT:
        kitty["env"] = {"CLIPS_STUDIO_API": f"http://127.0.0.1:{int(port)}"}
    out = {KITTY: kitty}
    if editor:
        out[EDITOR] = {"command": editor, "args": ["--mcp", "window"], "env": {}}
    for entry in out.values():
        for part in [entry["command"], *entry["args"]]:
            if '"' in part or "\n" in part:
                raise ValueError("A path holds a character a command line can't carry.")
    return out


def _quoted(part: str) -> str:
    return f'"{part}"' if (" " in part or "\\" in part or "/" in part or not part) else part


def _command_line(entry: dict) -> str:
    return " ".join([f'"{entry["command"]}"', *(_quoted(a) for a in entry["args"])])


def toml_string(value: str) -> str:
    """A TOML basic string (Codex's config.toml)."""
    out = []
    for ch in str(value):
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ord(ch) < 0x20 or ch == "\x7f":
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def lines(found: dict) -> dict:
    """The text of each tab of the card, ready to paste."""
    claude_code = []
    for name, entry in found.items():
        env = "".join(f" --env {k}={v}" for k, v in entry["env"].items())
        claude_code.append(f"claude mcp add --scope user{env} {name} -- {_command_line(entry)}")
    desktop = {"mcpServers": {name: {"command": e["command"], "args": e["args"], **({"env": e["env"]} if e["env"] else {})}
                              for name, e in found.items()}}
    codex = []
    for name, entry in found.items():
        block = [f"[mcp_servers.{name}]", f"command = {toml_string(entry['command'])}",
                 "args = [" + ", ".join(toml_string(a) for a in entry["args"]) + "]"]
        if entry["env"]:
            block.append("env = { " + ", ".join(f"{k} = {toml_string(v)}" for k, v in entry["env"].items()) + " }")
        codex.append("\n".join(block))
    other = []
    for entry in found.values():
        env = "".join(f"{k}={v} " for k, v in entry["env"].items())
        other.append(f"{env}{_command_line(entry)}")
    return {"claude_code": "\n".join(claude_code), "claude_desktop": json.dumps(desktop, indent=2),
            "codex": "\n\n".join(codex), "other": "\n".join(other), "editor": EDITOR in found}


def state(bridge, on: bool) -> dict:
    """{on, serving, reason}: what main last reported doing with the switch."""
    if not on:
        return {"on": False, "serving": False, "reason": "off"}
    if bridge is None:
        return {"on": True, "serving": False, "reason": "no_project"}
    status = bridge.status()
    told = bridge.outside()
    if not status.get("seen"):
        return {"on": True, "serving": False, "reason": "no_project"}
    reason = told.get("reason") if told.get("reason") in REASONS else "no_project"
    # Main's word that the editor serves its project counts while another page
    # (Settings, where this card is) hides the Editor page: the project is
    # still open there and AI apps can still edit it.
    if told.get("on") and reason in ("", "serving"):
        return {"on": True, "serving": True, "reason": "serving"}
    if not status.get("shown"):
        return {"on": True, "serving": False, "reason": "no_project"}
    if reason in ("serving", "off"):
        reason = "no_project"
    return {"on": True, "serving": False, "reason": reason}


def install(app, *, db, session_secret: str, data_dir, bridge) -> None:
    def guard(request: Request) -> None:
        if not session.matches(session_secret, request.headers.get(session.HEADER)):
            raise HTTPException(403, f"This needs the {session.HEADER} header. The desktop app sends it; a "
                                     f"script finds it in {session.path(data_dir)}.")
        if not local_origin(request.headers.get("origin"), request.headers.get("host")):
            raise HTTPException(403, "This can only be used from the Clips Kitty app on this PC.")

    def saved() -> bool:
        d = db()
        try:
            return d.get_flag(FLAG, "") == "1"
        finally:
            d.close()

    if bridge is not None:
        bridge.set_ai_apps(saved())

    def answer(request: Request, on: bool) -> dict:
        try:
            found = servers(port=request.url.port or DEFAULT_PORT)
            text = lines(found)
        except ValueError:
            text = None
        return {**state(bridge, on), "lines": text}

    @app.get("/editor/ai-apps", dependencies=[Depends(guard)])
    def get_ai_apps(request: Request):
        """The "Let AI apps edit the open project" switch, whether the editor
        serves outside apps now (and why not), and the setup lines."""
        return answer(request, saved())

    @app.put("/editor/ai-apps", dependencies=[Depends(guard)])
    def put_ai_apps(body: SwitchIn, request: Request):
        """Turn the switch on or off. Main hears it within a second."""
        d = db()
        try:
            d.set_flag(FLAG, "1" if body.on else "")
        finally:
            d.close()
        if bridge is not None:
            bridge.set_ai_apps(body.on)
        return answer(request, body.on)
