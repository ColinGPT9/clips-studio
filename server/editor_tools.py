"""AI Chat's editing tools for the project Clips Kitty Editor shows (editor
suite step K6): "add a title that says GG WP at 2 seconds", "cut the first
second", "make the captions yellow and bigger", "mute the music".

Seven small tools with plain arguments, offered to AI Chat only while a
project is open on the Editor page (agent.editor_tools_offered). They are
NOT Clips Kitty MCP tools (server/mcp.py): an outside AI app edits through
the editor's own MCP instead ("Connect AI apps", server/ai_apps_api.py).

No tool takes a project, a path, an id or a file: the project is always the
one the desktop app's main process reports as shown (live.Bridge.status),
and titles are named by the number editor_summary gave them. The model only
proposes; kitty_editor/typed.py plans Concat's own commands, ops.check checks
them, and live.act sends them as ONE undo step (Ctrl+Z in the editor takes
the change back). Every answer is read back from the editor, and a refusal
starts with "Not done:" (the claim check counts it as nothing changed).
"""

from __future__ import annotations

import threading

from kitty_editor import live, registry, typed

NOT_OPEN = "Not done: no project is open on the Editor page. Open a clip there first."
NOT_LIVE = ("Not done: the editor can't take changes from AI Chat right now. Close the project and open it "
            "again, then ask again.")
UNDO_HINT = "Ctrl+Z in the editor takes it back."

_NUMBER = {"type": "number"}
_COLOUR = {"type": "string", "description": "A colour name (" + ", ".join(typed.COLOURS) + ") or a code like #ff8800."}
_SIZE = {"type": "string", "enum": ["bigger", "smaller", "small", "medium", "large"]}
_PLACE = {"type": "string", "enum": ["top", "middle", "bottom"]}


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties, "required": required or [],
                            "additionalProperties": False}}


EDITOR_TOOLS = [
    _tool("editor_summary",
          "What is in the clip open in the editor: its length, its titles (numbered), captions, music and sound. "
          "Changes nothing.", {}),
    _tool("editor_add_title",
          "Add a title (words on screen) to the clip open in the editor.",
          {"text": {"type": "string", "description": "The words."},
           "start": {**_NUMBER, "description": "Seconds from the start of the clip."},
           "duration": {**_NUMBER, "description": "How many seconds it shows. 3 when not said."},
           "place": _PLACE},
          ["text", "start"]),
    _tool("editor_change_title",
          "Change or remove one title of the clip open in the editor, by its number from editor_summary.",
          {"title": {"type": "integer", "description": "The title's number."},
           "text": {"type": "string", "description": "New words."},
           "start": {**_NUMBER, "description": "New start, seconds from the start of the clip."},
           "color": _COLOUR, "size": _SIZE, "place": _PLACE,
           "remove": {"type": "boolean"}},
          ["title"]),
    _tool("editor_cut",
          "Cut a stretch out of the clip open in the editor. The rest closes up; on a gaming clip every section "
          "and the captions are cut with it.",
          {"start": {**_NUMBER, "description": "Seconds from the start of the clip."},
           "end": {**_NUMBER, "description": "Seconds from the start of the clip."}},
          ["start", "end"]),
    _tool("editor_captions",
          "Change the look of every caption of the clip open in the editor, or hide or show them.",
          {"color": _COLOUR, "size": _SIZE, "place": _PLACE,
           "hide": {"type": "boolean", "description": "true hides the captions, false shows them."}}),
    _tool("editor_volume",
          "Mute, unmute or set the volume of the music or the video's own sound in the clip open in the editor.",
          {"what": {"type": "string", "enum": ["music", "video", "all"]},
           "level": {"type": "string", "description": "mute, unmute, or a percent from 0 to 200 like 50."}},
          ["what", "level"]),
    _tool("editor_undo",
          "Take back the last change AI Chat made in the editor (only when nothing else changed since).", {}),
]
NAMES = frozenset(t["name"] for t in EDITOR_TOOLS)
READ_ONLY = frozenset({"editor_summary"})

# The last change AI Chat made, per project: {"rev_after": n}. In memory; a
# change made by hand moves the editor's revision, and editor_undo refuses.
_last: dict[str, dict] = {}
_last_lock = threading.Lock()


def _shown(bridge) -> tuple[str, dict] | None:
    if bridge is None:
        return None
    state = bridge.status()
    shown = state.get("shown") or {}
    pid = shown.get("project_id")
    if not pid or not registry.is_id(str(pid)):
        return None
    return str(pid), state


def _clean(args) -> dict:
    """Only the arguments the tools know: a model that adds a project, a
    path or an id gets them dropped, never used."""
    known = {k for t in EDITOR_TOOLS for k in t["inputSchema"]["properties"]}
    return {k: v for k, v in (args or {}).items() if k in known} if isinstance(args, dict) else {}


def _refused(e: Exception) -> str:
    if isinstance(e, live.NotShown):
        return NOT_LIVE
    return f"Not done: {e}"


def run_tool(bridge, data_dir, name: str, arguments: dict | None) -> tuple[str, bool]:
    """One editing tool on the shown project: (the answer for the model,
    whether the project changed)."""
    if name not in NAMES:
        return f"Not done: there is no editor tool called {name}.", False
    args = _clean(arguments)
    found = _shown(bridge)
    if found is None:
        return NOT_OPEN, False
    pid, state = found
    if not (state.get("seen") and state.get("live")):
        return NOT_LIVE, False
    try:
        manifest = registry.load(data_dir, pid)
    except registry.NotFound:
        return NOT_OPEN, False
    path = live.project_dir(data_dir, pid)
    try:
        if name == "editor_undo":
            return _undo(bridge, pid, path)
        if name == "editor_summary":
            snap = bridge.read(pid, path)
            if snap.document is None:
                return "Not done: the editor didn't send the project.", False
            return typed.summary(snap.document, manifest), False
        return _change(bridge, data_dir, pid, path, manifest, name, args)
    except typed.Bad as e:
        return f"Not done: {e}", False
    except (live.NotShown, live.Refused) as e:
        return _refused(e), False


def _change(bridge, data_dir, pid: str, path: str, manifest: dict, name: str, args: dict) -> tuple[str, bool]:
    plan = typed.PLANNERS[name]
    for attempt in range(live.TRIES):
        snap = bridge.read(pid, path)
        if snap.document is None:
            return "Not done: the editor didn't send the project.", False
        commands = plan(snap.document, args, manifest)
        try:
            done = live.act(bridge, data_dir, pid, commands, rev=snap.rev, kind="chat")
        except live.Refused as e:
            if e.code == "conflict" and attempt + 1 < live.TRIES:
                continue
            raise
        with _last_lock:
            _last.clear()
            _last[pid] = {"rev_after": done.rev_after}
        after = bridge.read(pid, path).document or {}
        said, differs = typed.verify(name, snap.document, after, args, manifest)
        if differs:
            return (f"The editor took the change, but it doesn't look as expected: {differs}. Check the timeline; "
                    f"{UNDO_HINT}"), True
        tabs = [t for t in snap.document.get("timelines") or () if isinstance(t, dict)]
        note = ""
        if len(tabs) > 1:
            note = (f" Changed the {typed.active(snap.document).get('name') or 'open'} timeline. "
                    "The other language tabs are as they were.")
        return f"Done in the editor: {said}.{note} {UNDO_HINT}", True
    raise live.Refused("conflict")


def _undo(bridge, pid: str, path: str) -> tuple[str, bool]:
    with _last_lock:
        last = _last.get(pid)
    if not last:
        return "Not done: AI Chat hasn't changed this project, so there is nothing of its to take back. " \
               "Ctrl+Z in the editor undoes the last change.", False
    snap = bridge.read(pid, path, document=False)
    if snap.rev != last["rev_after"]:
        return "Not done: the project changed after AI Chat's change, so it wasn't undone here. " \
               "Ctrl+Z in the editor undoes the last change.", False
    bridge.undo(pid, path, rev=snap.rev)
    with _last_lock:
        _last.pop(pid, None)
    return "Done in the editor: took back AI Chat's last change. Ctrl+Y in the editor brings it back.", True


def forget() -> None:
    """For tests: no change remembered."""
    with _last_lock:
        _last.clear()
