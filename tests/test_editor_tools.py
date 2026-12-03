"""Editor suite step K6: AI Chat's editor tools (server/editor_tools.py) on
the project the editor shows, through KL's live path, with a fake bridge:

- offered only while the place line says a project is open on the Editor
  page, and never Clips Kitty MCP tools;
- the project is always the shown one, whatever the model passes;
- one live.act per change (one undo step), kind "chat", never a kittyPatch;
- refusals start with "Not done:"; replies are read back from the editor;
- editor_undo only after this chat's change and only at its revision;
- the switch "Let AI apps edit the open project" reaches main through the
  poll (kitty_editor/live.py)."""

from __future__ import annotations

import copy
import threading
import time

import k6_docs as docs
import pytest

from kitty_editor import live, registry
from server import agent, editor_tools

PLACE = 'the Editor page (Clips Kitty Editor), with clip 12 of video abc open ("Big clutch"); editor project ' + "a" * 32


class FakeBridge:
    """live.Bridge's surface as editor_tools and live.act use it."""

    def __init__(self, pid, path, document, *, live_on=True, seen=True):
        self.pid, self.path, self.doc = pid, path, document
        self.rev = 5
        self.live_on, self.seen = live_on, seen
        self.applied: list = []
        self.undone: list = []
        self.refuse: list = []          # codes to refuse the next applies with
        self.broken = False             # the editor takes a change but shows another

    def status(self):
        shown = {"project_id": self.pid, "path": self.path, "ready": True} if self.pid else None
        return {"shown": shown, "live": self.live_on, "seen": self.seen}

    def shown(self, project_id):
        return bool(self.seen and self.live_on and project_id == self.pid)

    def read(self, project_id, path, *, document=True, **_):
        assert project_id == self.pid and path == self.path
        return live.Snapshot(document=copy.deepcopy(self.doc) if document else None, rev=self.rev)

    def apply(self, project_id, path, command, *, rev, **_):
        assert project_id == self.pid
        if self.refuse:
            raise live.Refused(self.refuse.pop(0))
        if rev != self.rev:
            raise live.Refused("conflict")
        self.applied.append(command)
        if not self.broken:
            docs.apply(self.doc, command)
        self.rev += 1
        return live.Applied(rev_before=rev, rev_after=self.rev)

    def undo(self, project_id, path, *, rev, **_):
        self.undone.append(rev)
        self.rev += 1
        return live.Applied(rev_before=rev, rev_after=self.rev)


@pytest.fixture
def shown(tmp_path):
    editor_tools.forget()
    data = tmp_path / "data"
    project = registry.save(data, {"schema": registry.SCHEMA, "id": registry.new_id(), "name": "Big clutch",
                                   "kind": "clip", "state": "ready", "clip": {"id": 12, "video_id": "abc"},
                                   "exports": [], "notes": []})
    folder = registry.folder(data, project["id"]) / "p" / "Clip"
    folder.mkdir(parents=True)
    registry.update(data, project["id"], lambda m: m.update(project_dir=str(folder)))
    bridge = FakeBridge(project["id"], str(folder), docs.gaming())
    yield bridge, data
    editor_tools.forget()


def test_offered_only_with_a_project_open_on_the_editor_page_and_never_as_mcp_tools():
    from server.mcp import TOOLS

    assert agent.editor_tools_offered(PLACE)
    assert agent.editor_tools_offered("the Editor page (Clips Kitty Editor), editing the whole video abc; "
                                      "no single clip is open")
    for nothing in ("the Editor page (Clips Kitty Editor), on its list of projects; no clip is open",
                    "the Editor page (Clips Kitty Editor), opening a project; no clip is open yet",
                    "the Clips page", ""):
        assert not agent.editor_tools_offered(nothing)
        assert agent.editor_note(nothing) == ""
    assert "Never say something changed unless" in agent.editor_note(PLACE)
    assert not editor_tools.NAMES & {t["name"] for t in TOOLS}
    for tool in editor_tools.EDITOR_TOOLS:
        props = tool["inputSchema"]["properties"]
        assert not {"project", "project_id", "path", "file", "clip_id", "track_id"} & set(props)
    assert len(agent.tool_specs(editor_tools.EDITOR_TOOLS)) == 7


def test_a_title_lands_as_one_chat_change_on_the_shown_project(shown):
    bridge, data = shown
    text, changed = editor_tools.run_tool(bridge, data, "editor_add_title",
                                          {"text": "GG WP", "start": 2, "place": "top",
                                           "project_id": "b" * 32, "path": "C:/elsewhere"})
    assert changed and text.startswith('Done in the editor: added the title "GG WP" at 2.0 s for 3.0 s, top.')
    assert text.endswith("Ctrl+Z in the editor takes it back.")
    assert len(bridge.applied) == 1 and bridge.applied[0]["op"] == "addTextClip"


def test_a_cut_on_a_gaming_clip_is_one_change_and_says_every_section(shown):
    bridge, data = shown
    text, changed = editor_tools.run_tool(bridge, data, "editor_cut", {"start": 0, "end": 1})
    assert changed and "every section of the picture" in text, text
    # One apply: the caption over the cut trimmed (no ripple), then the main lane.
    assert len(bridge.applied) == 1 and bridge.applied[0]["op"] == "batch"
    assert [(c["clipId"], c["ripple"]) for c in bridge.applied[0]["commands"]] == [("k1", False), ("g1", True)]


def test_language_tabs_are_named(shown):
    bridge, data = shown
    bridge.doc = docs.gaming(tabs=2)
    text, _ = editor_tools.run_tool(bridge, data, "editor_volume", {"what": "music", "level": "mute"})
    assert "Changed the English timeline. The other language tabs are as they were." in text


@pytest.mark.parametrize("code", ["export", "sheet", "drag", "busy", "timeout"])
def test_refusals_start_with_not_done_and_change_nothing(shown, code):
    bridge, data = shown
    bridge.refuse = [code]
    text, changed = editor_tools.run_tool(bridge, data, "editor_cut", {"start": 0, "end": 1})
    assert not changed and text == "Not done: " + live.MESSAGES[code]
    assert bridge.applied == []


def test_three_conflicts_become_a_refusal_two_are_planned_again(shown):
    bridge, data = shown
    bridge.refuse = ["conflict", "conflict"]
    assert editor_tools.run_tool(bridge, data, "editor_volume", {"what": "music", "level": "mute"})[1]
    bridge.refuse = ["conflict"] * 3
    text, changed = editor_tools.run_tool(bridge, data, "editor_volume", {"what": "music", "level": "unmute"})
    assert not changed and text == "Not done: " + live.MESSAGES["conflict"]


def test_nothing_open_live_off_and_bad_arguments(shown):
    bridge, data = shown
    assert editor_tools.run_tool(None, data, "editor_summary", {}) == (editor_tools.NOT_OPEN, False)
    bridge.live_on = False
    assert editor_tools.run_tool(bridge, data, "editor_cut", {"start": 0, "end": 1})[0] == editor_tools.NOT_LIVE
    bridge.live_on = True
    text, changed = editor_tools.run_tool(bridge, data, "editor_add_title", {"text": "x", "start": 40})
    assert text == "Not done: the clip is 20.0 s long, so a title can't start at 40 s." and not changed
    assert editor_tools.run_tool(bridge, data, "editor_nope", {})[0].startswith("Not done:")
    gone = FakeBridge(None, "", {})
    assert editor_tools.run_tool(gone, data, "editor_summary", {})[0] == editor_tools.NOT_OPEN


def test_the_summary_changes_nothing(shown):
    bridge, data = shown
    text, changed = editor_tools.run_tool(bridge, data, "editor_summary", {})
    assert not changed and text.startswith('Open in the editor: clip 12 ("Big clutch")') and bridge.applied == []


def test_a_change_the_editor_shows_differently_is_said_honestly(shown):
    bridge, data = shown
    bridge.broken = True
    text, changed = editor_tools.run_tool(bridge, data, "editor_cut", {"start": 0, "end": 1})
    assert changed and text.startswith("The editor took the change, but it doesn't look as expected: nothing")


def test_undo_only_after_this_chats_change_and_at_its_revision(shown):
    bridge, data = shown
    text, _ = editor_tools.run_tool(bridge, data, "editor_undo", {})
    assert text.startswith("Not done: AI Chat hasn't changed this project")
    editor_tools.run_tool(bridge, data, "editor_volume", {"what": "music", "level": "mute"})
    bridge.rev += 1                                   # a change by hand
    assert editor_tools.run_tool(bridge, data, "editor_undo", {})[0].startswith("Not done: the project changed")
    editor_tools.run_tool(bridge, data, "editor_volume", {"what": "music", "level": "unmute"})
    text, changed = editor_tools.run_tool(bridge, data, "editor_undo", {})
    assert changed and text.startswith("Done in the editor: took back") and bridge.undone == [bridge.rev - 1]
    assert editor_tools.run_tool(bridge, data, "editor_undo", {})[0].startswith("Not done")


def test_agent_offers_the_tools_and_routes_them_with_a_fake_model(shown, monkeypatch):
    """run() with a scripted model: the editor note is in the system prompt
    and the tool's Done text comes back as the step's result."""
    bridge, data = shown
    import requests

    calls = iter([
        {"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "editor_add_title", "arguments": {"text": "GG WP", "start": 2}}}]}},
        {"message": {"role": "assistant", "content": "Added it."}},
    ])
    seen = {}

    class R:
        def __init__(self, body):
            self.body = body
            self.status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return self.body

    def post(url, json=None, **_):
        seen.setdefault("system", json["messages"][0]["content"])
        seen.setdefault("tools", [t["function"]["name"] for t in json.get("tools") or ()])
        return R(next(calls))

    monkeypatch.setattr(requests, "post", post)
    from server.mcp import TOOLS

    def call_tool(name, arguments):
        return editor_tools.run_tool(bridge, data, name, arguments)[0], None

    out = agent.run("add GG WP at 2 seconds", [], TOOLS + editor_tools.EDITOR_TOOLS, call_tool,
                    "http://127.0.0.1:11434", "gemma4:e4b", context=PLACE)
    assert "editor_add_title" in seen["tools"] and "A project is open in Clips Kitty Editor" in seen["system"]
    assert out["steps"][0]["result"].startswith("Done in the editor: added the title")


# ---- the route -------------------------------------------------------------------------------------------

def test_the_tool_route_needs_the_session_and_answers(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from plugins import session
    from server import editor_live_api

    monkeypatch.setattr(session, "matches", lambda secret, given: given == secret)
    app = FastAPI()
    editor_live_api.install(app, data_dir=tmp_path, session_secret="s" * 64, bridge_secret="b" * 64)
    client = TestClient(app, base_url="http://127.0.0.1")
    assert client.post("/editor/live/shown/tool", json={"tool": "editor_summary"}).status_code == 403
    r = client.post("/editor/live/shown/tool", json={"tool": "editor_summary"},
                    headers={"X-Clips-Kitty-Session": "s" * 64})
    assert r.status_code == 200 and r.json() == {"ok": False, "changed": False, "text": editor_tools.NOT_OPEN}


# ---- the switch through the poll --------------------------------------------------------------------------

def test_the_switch_is_off_by_default_and_wakes_a_held_poll():
    bridge = live.Bridge()
    assert bridge.outside() == {"ai_apps": False, "on": False, "reason": "off"}
    assert bridge.poll({"shown": None, "ai_apps": False}, hold=0)["ai_apps"] is False
    got = {}

    def held():
        t = time.monotonic()
        got["answer"] = bridge.poll({"shown": None, "ai_apps": False}, hold=10)
        got["took"] = time.monotonic() - t

    thread = threading.Thread(target=held)
    thread.start()
    time.sleep(0.3)
    bridge.set_ai_apps(True)
    thread.join(5)
    assert got["answer"]["ai_apps"] is True and got["took"] < 3
    bridge.poll({"shown": None, "ai_apps": True, "outside": {"on": True, "reason": "serving"}}, hold=0)
    assert bridge.outside() == {"ai_apps": True, "on": True, "reason": "serving"}
    bridge.set_ai_apps(False)
    assert bridge.outside()["on"] is False


# ---- black-box fix round 1: nothing open, honest answers --------------------------------------------------

EMPTY = "the Editor page (Clips Kitty Editor), on its list of projects; no clip is open"
WHOLE = 'the Editor page (Clips Kitty Editor), editing the whole video abc ("Stream"); no single clip is open'


def test_an_edit_with_nothing_open_is_caught_and_other_asks_are_not():
    assert agent.editor_page_empty(EMPTY)
    assert agent.editor_page_empty("the Editor page (Clips Kitty Editor), opening a project; no clip is open yet")
    assert not agent.editor_page_empty(PLACE) and not agent.editor_page_empty(WHOLE)
    assert not agent.editor_page_empty("the Clips page")
    for ask in ("add a title that says HELLO at 1 second", "cut the first second", "cut the last 2 seconds",
                "make the captions yellow and bigger", "mute the music", "turn the volume down"):
        assert agent.asks_for_edit(ask), ask
    for ask in ("make clips from my newest video", "schedule my clips 5 a day", "what is in this clip?",
                "list my videos", "add a GG pop to clip 12"):
        assert not agent.asks_for_edit(ask), ask


def test_a_clip_the_person_did_not_choose_is_never_changed_from_the_editor_page():
    msg = "add a title that says HELLO at 1 second"
    assert agent.clip_unchosen(EMPTY, msg) and agent.clip_unchosen(WHOLE, msg)
    assert not agent.clip_unchosen(EMPTY, "add a GG pop to clip 12")
    assert not agent.clip_unchosen(PLACE, msg)
    assert not agent.clip_unchosen("the Clips page", msg)
    assert agent.NO_CLIP_CHOSEN.startswith("Not done:")


def test_the_answer_says_what_the_editor_did():
    names = editor_tools.NAMES
    step = lambda tool, result: {"tool": tool, "arguments": {}, "result": result}  # noqa: E731
    done = {"reply": "Added it.", "steps": [step("editor_add_title", "Done in the editor: added the title.")]}
    assert agent.editor_reply(done, "add a title", True, names) == done
    # A refusal is said in the tool's own words, never "I'll do it after the export".
    refused = {"reply": "I will do it right after the export.",
               "steps": [step("editor_cut", "Not done: the editor is exporting. Ask again once it has finished.")]}
    assert agent.editor_reply(refused, "cut the first second", True, names)["reply"].startswith(
        "Not done: the editor is exporting")
    # A change claimed with no tool at all is not a change.
    claimed = {"reply": 'I have added the title "HELLO" starting at 1 second.', "steps": []}
    assert agent.editor_reply(claimed, "add a title that says HELLO at 1 second", True, names)["reply"] == \
        agent.NOTHING_CHANGED
    # Another tool speaks for itself, a plain answer is left alone, and so is
    # everything when the editor tools were not offered.
    other = {"reply": "I have added the animation.", "steps": [step("add_animation", "Queued.")]}
    assert agent.editor_reply(other, "add a title animation", True, names) == other
    plain = {"reply": "The clip has two titles.", "steps": []}
    assert agent.editor_reply(plain, "what titles are in it?", True, names) == plain
    assert agent.editor_reply(claimed, "add a title that says HELLO", False, names) == claimed
