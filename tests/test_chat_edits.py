"""AI Chat edits the project open on the Editor page with the editor's own
MCP server (kitty_editor/chat_tools.py): what is offered, the relay, the
checks before a change, undo, and the words of the reply.

The MCP server is a stand-in that speaks its protocol
(tests/fakes/fake_window_mcp.py); the window is a document with the editor's
arithmetic. The last test runs the real editor, where one is installed."""

import copy
import json
import os
import socket
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_editor_live_layout import FakeEditor

from kitty_editor import automation, chat_tools, live, registry
from kitty_editor import doc as docs
from server import agent

PID = "0123456789abcdef0123456789abcdef"
PLACE = f"the Editor page (Clips Kitty Editor), with clip 12 of video abc open; editor project {PID}"
STANDIN = Path(__file__).resolve().parent / "fakes" / "fake_window_mcp.py"
HOME = os.path.abspath("project-home")
T = docs.ticks
LANE = {"game": "t2", "cam": "t3", "caps": "t4", "top": "t5"}


# ---- a project and its window ------------------------------------------------------------------

def picture(lane, start, length, link=None, src=0.0, **more):
    return {"lane": LANE[lane], "start": T(start), "len": T(length), "name": "clip",
            "content": {"media": {"media": "m1", "time": {"linear": {"src_in": T(src), "speed": {"num": 1, "den": 1}}}}},
            **({"kittyTimeLink": link} if link else {}), **more}


def words(lane, start, length, text="Hi", **more):
    return {"lane": LANE[lane], "start": T(start), "len": T(length), "name": text, "content": {"title": {"content": text}},
            **more}


def document(**items):
    """A gaming clip: the game, its webcam (linked), one caption."""
    base = {"c1": picture("game", 0, 20, "a", 100), "c2": picture("cam", 0, 20, "a", 100),
            "c3": words("caps", 1, 2, "hello there", kittyLookLink="x")}
    return {"concat-project": 1, "mint": {"0": 90}, "view": {"showing": "tl1", "tabs": ["tl1"]},
            "media": {"m1": {"path": "D:\\secret folder\\stream.mp4", "name": "stream.mp4", "length": T(600),
                             "has_sound": True, "size": {"width": 1920, "height": 1080}}},
            "sequences": {"tl1": {"name": "Timeline 1", "frame": {"width": 1080, "height": 1920,
                                                                  "rate": {"num": 30, "den": 1}}}},
            "lanes": {"t2": {"sequence": "tl1", "order": "b", "kittyRole": "game"},
                      "t3": {"sequence": "tl1", "order": "d", "kittyRole": "cam"},
                      "t4": {"sequence": "tl1", "order": "f"}, "t5": {"sequence": "tl1", "order": "h"}},
            "items": {**base, **items}}


class Screen(FakeEditor):
    """The window: Concat's commands on the document, one undo step each.
    `next` says what the next apply does instead: "timeout" (nothing goes in
    and no answer), "late" (it goes in, no answer), or a refusal's code."""

    def __init__(self, raw):
        super().__init__(raw)
        self.next, self.got = [], []

    def by_hand(self, start=5.0):
        self.apply({"op": "addTextClip", "start": start, "duration": 1, "style": {"content": "mine"}}, self.rev)

    def one(self, command):
        """One part of a batch: no link is followed there."""
        items = self.raw["items"]
        for move in command.get("moves") or ():
            items[move["clipId"]]["start"] = T(move["start"])
        if command["op"] == "trimClip":
            item, by = items[command["clipId"]], T(command["delta"])
            if command["edge"] == "end":
                item["len"] += by
            else:
                item.update(start=item["start"] + by, len=item["len"] - by, offset=item.get("offset", 0) + by)
        elif command["op"] == "removeClips":
            self.remove(command["clipIds"], command["ripple"])
        elif command["op"] == "setClipSpeed":
            self.speed([command["clipId"]], command["speed"], command["ripple"])
        elif command["op"] == "setClipTransform":
            items[command["clipId"]].setdefault("picture", {})["offset_y"] = command["offsetY"]
        elif command["op"] == "updateClip":
            text, item = command["patch"]["text"], items[command["clipId"]]
            item["content"]["title"] = {own: text[name] for name, own, default in docs.TITLE if text.get(name, default) != default}
            item["name"] = text["content"]

    def apply(self, command, rev):
        how = self.next.pop(0) if self.next else ""
        if how and how != "late":
            raise live.Refused(how, detail="the export window is open" if how == "sheet" else "")
        if rev != self.rev:
            raise live.Refused("conflict", rev=self.rev)
        self.got.append(command)
        before, made = copy.deepcopy(self.raw), None
        items = self.raw["items"]
        named = command.get("clipIds") or [command.get("clipId")]
        links = {items[i].get("kittyTimeLink") for i in named if i in items} - {None}
        group = [i for i, v in items.items() if i in named or v.get("kittyTimeLink") in links]
        op = command["op"]
        if op == "addTextClip":
            made = self.mint("c")
            items[made] = words("top", command["start"], command.get("duration") or 4, command["style"]["content"])
            items[made]["content"]["title"].update({k: v for k, v in command["style"].items() if k == "color"})
        elif op == "splitClips":
            at, fresh = T(command["time"]), self.mint("k")
            for i in group:
                v = items[i]
                if v["start"] < at < v["start"] + v["len"]:
                    head, new = at - v["start"], self.mint("c")
                    items[new] = copy.deepcopy(v)
                    items[new].update(start=at, len=v["len"] - head, offset=v.get("offset", 0) + head)
                    if v.get("kittyTimeLink"):
                        items[new]["kittyTimeLink"] = fresh
                    v["len"] = head
                    made = new if i in named else made
        elif op == "batch":
            for part in command["commands"]:
                self.one(part)
        elif op == "removeClips":
            self.remove(group, command.get("ripple"))
        elif op == "setClipSpeed":
            self.speed(group, command["speed"], command.get("ripple"))
        elif op == "updateClip":
            sound = items[command["clipId"]].setdefault("sound", {})
            sound.update({k: v for k, v in command["patch"].items() if k in ("volume", "muted")})
        if op != "addTextClip" and docs.view(before) == docs.view(self.raw):
            self.raw = before       # as the real one: no step, no new revision
            return None
        self.undos.append(before)
        self.rev += 1
        if how == "late":
            raise live.Refused("timeout")
        return made

    def speed(self, group, speed, ripple):
        items = self.raw["items"]
        for i in group:
            was = items[i]["len"]
            items[i]["len"] = round(was / speed)
            for v in items.values():
                if ripple and v["lane"] == items[i]["lane"] and v["start"] > items[i]["start"]:
                    v["start"] += items[i]["len"] - was
            items[i]["content"]["media"]["time"]["linear"]["speed"] = docs.ratio(speed)

    def remove(self, group, ripple):
        items = self.raw["items"]
        for i in group:
            gone = items.pop(i)
            for v in items.values():
                if ripple and v["lane"] == gone["lane"] and v["start"] > gone["start"]:
                    v["start"] -= gone["len"]

    def undo_step(self, rev):
        how = self.next.pop(0) if self.next else ""
        if how and how != "late":
            raise live.Refused(how)
        if rev != self.rev:
            raise live.Refused("conflict", rev=self.rev)
        self.undo()
        if how == "late":
            raise live.Refused("timeout")
        return self.rev


class Bridge:
    """live.Bridge as AI Chat uses it, straight onto a Screen."""

    def __init__(self, screen, project_id=PID):
        self.screen, self.project_id, self.reads_fail = screen, project_id, 0

    def status(self):
        return {"shown": {"project_id": self.project_id, "ready": True} if self.screen else None, "seen": True,
                "live": True}

    def shown(self, project_id):
        return self.screen is not None and project_id == self.project_id

    def ready(self, project_id, path, timeout=5.0):
        pass

    def read(self, project_id, path, **kw):
        if self.screen is None:
            raise live.NotShown(project_id)
        if self.reads_fail:
            raise live.Refused("timeout")
        raw = copy.deepcopy(self.screen.raw)
        return live.Snapshot(document=docs.view(raw), raw=raw, rev=self.screen.rev)

    def apply(self, project_id, path, command, *, rev, timeout=15.0):
        if self.screen is None:
            raise live.NotShown(project_id)
        made = self.screen.apply(command, rev)
        return live.Applied(rev_before=rev, rev_after=self.screen.rev, created_id=made)

    def undo(self, project_id, path, *, rev, timeout=15.0):
        return live.Applied(rev_before=rev, rev_after=self.screen.undo_step(rev))


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """open(document or Screen) -> (the edits for one message, the screen)."""
    monkeypatch.setattr(registry, "load", lambda data_dir, project_id: {"kind": "clip", "project_dir": HOME})
    monkeypatch.setattr(automation, "window_command", lambda exe: [sys.executable, str(STANDIN)])
    the_desk, opened = chat_tools.Desk(), []

    def start(what=None, bridge=None):
        screen = what if isinstance(what, Screen) else Screen(what or document())
        bridge = bridge or Bridge(screen)
        edits, note = the_desk.open(bridge, tmp_path, PID, "editor", tmp_path / "chat.log")
        if edits is not None:
            opened.append(edits)
        start.note, start.bridge = note, bridge
        return edits, screen

    start.desk = the_desk
    yield start
    for edits in opened:
        edits.close()


def pieces(screen, lane="game"):
    return [(round(c["start"], 2), round(c["duration"], 2)) for c in sorted(
        screen.doc["timelines"][0]["clips"], key=lambda c: c["start"]) if c["trackId"] == LANE[lane]]


def ids(screen):
    return [c["id"] for c in chat_tools.main_pieces(screen.doc)]


# ---- what is offered -----------------------------------------------------------------------------

def test_the_tools_are_the_editors_own_from_its_live_list_without_the_path(desk):
    edits, _ = desk()
    assert [t["name"] for t in edits.tools] == list(chat_tools.NAMES)
    assert edits.tools[0] == chat_tools.CUT_TOOL and chat_tools.NAMES[0] == "cut_out"      # the app's own
    speed = next(t for t in edits.tools if t["name"] == "clip_speed")
    assert speed["description"] == "Speed, in the editor's own words."
    assert "path" not in json.dumps(edits.tools)
    assert speed["inputSchema"]["required"] == ["clipId", "speed", "ripple"]
    # The model is told the pieces; no caption, webcam piece or file path.
    assert "Its pieces are c1;" in edits.facts and '"id":"c1"' in edits.facts
    assert "c2" not in edits.facts and "hello there" not in edits.facts and "secret" not in edits.facts


def test_a_tool_the_editor_no_longer_has_is_not_offered(desk, monkeypatch):
    monkeypatch.setenv("FAKE_MCP_DROP", "title_add")
    assert "title_add" not in desk()[0].names


@pytest.mark.parametrize("gone", ["clips_split", "clips_remove"])
def test_without_split_or_remove_no_cutting_is_offered(desk, monkeypatch, gone):
    monkeypatch.setenv("FAKE_MCP_DROP", gone)
    edits, _ = desk()
    assert {t["name"] for t in edits.tools} == {"clip_update", "clip_speed", "title_add"}
    assert chat_tools.LINE_CUT not in edits.facts


@pytest.mark.parametrize(("name", "value"), [("FAKE_MCP_DROP", "timeline_read"), ("FAKE_MCP_NO_PATH", "1"),
                                             ("FAKE_MCP_DIE", "timeline_read")])
def test_no_tools_at_all_when_the_basics_fail(desk, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    assert desk()[0] is None and desk.note == ""
    monkeypatch.delenv(name)
    assert desk()[0] is not None                    # and the project is free again


def test_a_program_that_does_not_start_costs_only_the_tools(desk, monkeypatch):
    monkeypatch.setattr(automation, "window_command", lambda exe: ["no-such-program-here"])
    assert desk()[0] is None


BY_HAND = "You can do it by hand in the editor."


@pytest.mark.parametrize(("item", "what", "how"), [
    (words("top", 12, 3), "a title", 'Say "remove the title", or {first} first and add titles after.'),
    (words("top", 0, 20), "a title", 'Say "remove the title", or {first} first and add titles after.'),
    (picture("top", 4, 3, kittyAnimation={"file": "x"}), "an animation", BY_HAND),
    (picture("top", 4, 3, kittyVoice={"id": "v"}), "a voice-over", BY_HAND)])
def test_what_a_cut_would_leave_behind_is_named_and_nothing_is_cut(desk, item, what, how):
    """Told by the app: gemma4:e4b left out what was in the way. It names
    only what was asked for, and how to get on."""
    edits, screen = desk(document(c9=item))
    fits = f"the video has {what} that would no longer fit the picture."
    for call, said in ((CUT3, f"Nothing was cut: {fits} {how.format(first='cut')}"),
                       (("clip_speed", {"clipId": "c1", "speed": 2}),
                        f"The speed wasn't changed: {fits} {how.format(first='change the speed')}")):
        out, _ = chat([say(call), say(text="You can do that by hand.")], edits.call)
        assert out["reply"] == said
    assert screen.rev == 0


def test_a_title_at_the_start_does_not_hold_cutting_back(desk):
    assert "cut_out" in desk(document(c9=words("top", 0, 3)))[0].names


def test_a_project_with_no_picture_offers_no_cutting_and_never_fails(desk):
    raw = document()
    raw["items"] = {"c9": words("top", 0, 3)}
    assert desk(raw)[0].names == {"clip_update", "title_add", "title_change", "title_remove", "edit_undo"}
    assert chat_tools.loose(docs.view(raw)) == [] and chat_tools.main_pieces(docs.view(raw)) == []


def test_a_very_long_timeline_is_not_given_whole(desk):
    raw = document()
    raw["items"] = {f"c{n}": picture("game", n, 1, f"k{n}") for n in range(60)}
    edits, screen = desk(raw)
    assert edits.names == {"cut_out", "title_add", "title_change", "title_remove", "edit_undo"} and len(edits.facts) < 1500
    assert "too many pieces" in edits.facts
    edits.call("cut_out", {"from": 5.5, "to": 40})          # a cut needs no list of pieces
    assert len(pieces(screen)) == 26 and edits.lines()[0]["values"] == {"what": "5.5-40"}


# ---- the relay -----------------------------------------------------------------------------------

def _line(sock, message):
    sock.sendall((json.dumps(message) + "\n").encode())
    return sock.makefile("rb").readline()


def test_only_one_connection_with_the_token_is_taken(desk):
    window = chat_tools.Window(Bridge(Screen(document())), "D:/data", PID, {})
    relay = chat_tools.Relay(window)
    host, port = relay.address.split(":")
    try:
        with socket.create_connection((host, int(port)), timeout=5) as wrong:
            assert _line(wrong, {"id": 1, "method": "auth", "params": {"token": "no"}}) == b""
        with socket.create_connection((host, int(port)), timeout=5) as early:
            assert _line(early, {"id": 1, "method": "project.get", "params": {"path": HOME}}) == b""
        with socket.create_connection((host, int(port)), timeout=5) as right:
            assert b'"result": {}' in _line(right, {"id": 1, "method": "auth", "params": {"token": relay.token}})
            with pytest.raises(OSError):
                socket.create_connection((host, int(port)), timeout=1)
            for method in ("export.start", "project.open", "project.save", "nonsense"):
                assert b'"error"' in _line(right, {"id": 2, "method": method, "params": {"path": HOME}})
            # Another project's path, and an answer even to a broken line.
            assert b"not the project open" in _line(right, {"id": 3, "method": "project.get", "params": {"path": "D:/x"}})
            right.sendall(b"{broken\n")
            assert b'"error"' in right.makefile("rb").readline()
            whole = _line(right, {"id": 4, "method": "project.get", "params": {"path": HOME}}).decode()
            assert "secret folder" not in whole and "kitty" not in whole and "hello there" not in whole
    finally:
        relay.close()


@pytest.mark.parametrize("command", [
    {"op": "kittyPatch", "items": {}}, {"op": "addMedia", "item": {"$probe": "D:/x.mp4"}}, {"op": "removeTrack"},
    {"op": "batch", "commands": [{"op": "removeClips", "clipIds": ["c1"]}]}, None])
def test_no_other_command_goes_through(desk, command):
    screen = Screen(document())
    window = chat_tools.Window(Bridge(screen), "D:/data", PID, {})
    with pytest.raises(chat_tools.No):
        window.answer("edit.apply", {"path": HOME, "command": command})
    assert screen.rev == 0


def test_the_token_reaches_only_the_child_and_the_bridge_secret_never_does(desk, monkeypatch, tmp_path):
    monkeypatch.setenv("CLIPS_KITTY_BRIDGE_SECRET", "s3cret")
    monkeypatch.setenv("FAKE_MCP_PID", str(tmp_path / "pid.json"))
    edits, _ = desk()
    child = json.loads((tmp_path / "pid.json").read_text(encoding="utf-8"))
    assert child["env"]["CONCAT_API_TOKEN"] == edits._relay.token and "s3cret" not in json.dumps(child["env"])
    assert "CONCAT_API_TOKEN" not in os.environ and "CONCAT_API_ADDRESS" not in os.environ
    edits.close()
    assert edits._session.ended()


def test_a_cut_keeps_the_linked_pieces_together_and_the_models_path_is_ignored(desk):
    edits, screen = desk()
    text, extra = edits.call("cut_out", {"from": 3, "to": 5, "path": "D:/elsewhere"})
    assert pieces(screen) == pieces(screen, "cam") == [(0.0, 3.0), (3.0, 15.0)]
    assert [c["op"] for c in screen.got] == ["splitClips", "splitClips", "removeClips"] and edits.steps() == 3
    assert extra == {"said": "The stretch was cut out."} and json.loads(text)["done"] == "3 to 5 s is cut out."


@pytest.mark.parametrize(("args", "left", "said"), [
    ({"to": 3}, [(0, 17)], "0-3"), ({"from": 15}, [(0, 15)], "15-20"), ({"from": 0, "to": 3}, [(0, 17)], "0-3"),
    ({"from": 15, "to": 60}, [(0, 15)], "15-20"), ({"from": "4", "to": "9.5"}, [(0, 4), (4, 10.5)], "4-9.5"),
    ({"from": None, "to": 3}, [(0, 17)], "0-3"), ({"from": -5}, [(0, 15)], "15-20"),
    ({"from": -5, "to": 0}, [(0, 15)], "15-20"), ({"from": -5, "to": -2}, [(0, 15), (15, 2)], "15-18")])
def test_a_stretch_goes_and_the_rest_closes_up(desk, args, left, said):
    edits, screen = desk()
    edits.call("cut_out", args)
    assert pieces(screen) == pieces(screen, "cam") == left and edits.lines()[0]["values"] == {"what": said}


@pytest.mark.parametrize(("args", "left", "ops"), [
    ({"from": 5, "to": 9}, [(0, 5), (5, 12)], 1), ({"from": 4.99, "to": 9.01}, [(0, 5), (5, 12)], 1),
    ({"from": 3, "to": 11}, [(0, 3), (3, 10)], 3), ({"from": 6, "to": 7}, [(0, 5), (5, 1), (6, 2), (8, 12)], 3)])
def test_a_cut_makes_no_split_where_a_piece_begins_or_ends(desk, args, left, ops):
    edits, screen = desk(three())
    edits.call("cut_out", args)
    assert pieces(screen) == pieces(screen, "cam") == left and len(screen.got) == edits.steps() == ops


@pytest.mark.parametrize(("asked", "left", "said"), [
    ([(5, 8), (12, 14)], [(0, 5), (5, 4), (9, 6)], "5-8, 12-14"), ([(12, 14), (5, 8)], [(0, 5), (5, 4), (9, 6)], "5-8, 12-14"),
    ([(5, 8), (7, 10)], [(0, 5), (5, 10)], "5-10"), ([(6, 7), (5, 8)], [(0, 5), (5, 12)], "5-8"),
    ([(0, 4), (9, 20)], [(0, 5)], "0-4, 9-20"), ([(None, 4), (9, None)], [(0, 5)], "0-4, 9-20"),
    ([(5, 8), (8, 10)], [(0, 5), (5, 10)], "5-10"), ([(5, 8), (5, 8)], [(0, 5), (5, 12)], "5-8"),
    ([(5, 8), (6, 7)], [(0, 5), (5, 12)], "5-8")])
def test_the_times_of_every_cut_are_those_the_person_asked_in(desk, asked, left, said):
    """"5 to 8 and 12 to 14" took out 15 to 17 while the model did the sums."""
    edits, screen = desk()
    out, _ = chat([say(*(("cut_out", {"from": a, "to": b}) for a, b in asked)), say(text="Done.")], edits.call)
    assert pieces(screen) == pieces(screen, "cam") == left
    assert out["reply"].startswith(f"Cut out {said} s.\nThe video is now ")


def test_a_cut_after_a_speed_change_is_still_in_the_times_from_before_it(desk):
    edits, screen = desk()
    edits.call("clip_speed", {"clipId": "c1", "speed": 2})
    edits.call("cut_out", {"from": 6, "to": 9})
    edits.call("cut_out", {"from": 12, "to": 14})
    assert pieces(screen) == [(0, 3), (3, 1.5), (4.5, 3)]
    assert edits.lines()[0]["values"] == {"what": "6-9, 12-14"}


@pytest.mark.parametrize(("args", "said"), [
    ({}, chat_tools.WHOLE), ({"from": 0, "to": 20}, chat_tools.WHOLE), ({"from": 0.005, "to": 19.99}, chat_tools.WHOLE),
    ({"from": 9, "to": 4}, "A stretch can't end at 4 s when it starts at 9 s, so it wasn't cut."),
    ({"from": 4, "to": 4}, "A stretch can't end at 4 s when it starts at 4 s, so it wasn't cut."),
    ({"from": 40, "to": 44}, "The video ends at 20 s, so nothing was cut from 40 s."),
    ({"from": 20}, "The video ends at 20 s, so nothing was cut from 20 s."),
    ({"from": 4, "to": 4.02}, "From 4 to 4.02 s is shorter than one picture of the video, so it wasn't cut."),
    ({"from": -25}, "The video is only 20 s long, so nothing was cut."),
    ({"from": "the start", "to": 3}, chat_tools.NOT_SECONDS_PLAIN), ({"from": True}, chat_tools.NOT_SECONDS_PLAIN),
    ({"from": float("nan")}, chat_tools.NOT_SECONDS_PLAIN)])
def test_a_stretch_that_makes_no_sense_is_refused_before_anything_is_split(desk, args, said):
    edits, screen = desk()
    out, _ = chat([say(("cut_out", args)), say(text="I cut it.")], edits.call)
    assert out["reply"] == said and screen.rev == 0


def test_an_empty_stretch_between_the_pieces_is_not_cut(desk):
    raw = three()
    raw["items"].pop("c4"), raw["items"].pop("c5")
    for a, b in ((4, 11), (6, 8), (4, 7)):
        edits, screen = desk(copy.deepcopy(raw))
        assert "empty stretch between its pieces" in edits.call("cut_out", {"from": a, "to": b})[1]["said"]
        assert screen.rev == 0
        edits.close()
    edits, screen = desk(raw)
    edits.call("cut_out", {"from": 1, "to": 3})
    assert pieces(screen) == [(0, 1), (1, 2), (7, 12)]


@pytest.mark.parametrize("nth", [1, 2, 3])
@pytest.mark.parametrize("code", ["sheet", "drag", "busy", "failed"])
def test_a_cut_is_whole_or_not_at_all(desk, monkeypatch, code, nth):
    monkeypatch.setattr(chat_tools, "BACK_WAIT", 0)
    edits, screen = desk()
    edits.call(*MUTE)                               # another step of the reply: it stays
    before = copy.deepcopy(screen.raw["items"])
    # The window refuses the step, and one try to take the splits back.
    screen.next = [""] * (nth - 1) + [code] + ([code] if code in ("sheet", "drag", "busy") else [])
    out, _ = chat([say(("cut_out", {"from": 5, "to": 8})), say(text="I cut it.")], edits.call)
    assert out["reply"].startswith("The video's sound is now off.\nNothing was cut. ")
    assert screen.raw["items"] == before and edits.steps() == 1
    screen.next = []
    edits.call("cut_out", {"from": 5, "to": 8})
    assert pieces(screen) == [(0, 5), (5, 12)]


def test_splits_that_cannot_be_taken_back_are_told(desk, monkeypatch):
    monkeypatch.setattr(chat_tools, "BACK_WAIT", 0)
    edits, screen = desk()
    screen.next = [""] + ["drag"] * 9
    out, _ = chat([say(("cut_out", {"from": 5, "to": 8})), say(text="I cut it.")], edits.call)
    assert out["reply"] == f"Split at 5 s. Nothing was removed.\nNothing was cut. {live.MESSAGES['drag']}"
    assert edits.steps() == 1


def test_a_change_by_hand_in_the_middle_of_a_cut_leaves_the_split_and_says_so(desk):
    edits, screen = desk()
    real = desk.bridge.apply

    def apply(*a, **kw):
        if len(pieces(screen)) == 2:
            screen.by_hand()
        return real(*a, **kw)

    desk.bridge.apply = apply
    out, _ = chat([say(("cut_out", {"from": 5, "to": 8})), say(text="I cut it.")], edits.call)
    assert out["reply"] == f"Split at 5 s. Nothing was removed.\nNothing was cut. {chat_tools.CHANGED}"
    assert edits.steps() == 0 and pieces(screen) == [(0, 5), (5, 15)]


def test_an_edit_of_a_piece_reaches_all_of_it_after_a_cut(desk):
    """The model knows the pieces from before the cut."""
    edits, screen = desk()
    out, _ = chat([say(("cut_out", {"from": 5, "to": 8}), MUTE), say(("clip_speed", {"clipId": "c1", "speed": 2}))],
                  edits.call)
    assert "The speed is now 2x for the whole video." in out["reply"] and "sound is now off." in out["reply"]
    edits.close()
    edits, screen = desk(three())
    out, _ = chat([say(("cut_out", {"to": 5})), say(*(("clip_update", {"clipId": f"c{n}", "patch": {"muted": True}})
                                                     for n in (2, 4, 6)))], edits.call)
    assert out["reply"] == ("Cut out 0-5 s.\nThe video is now 16 s long. It was 21 s.\nThe video's sound is now off.")


def test_a_title_goes_above(desk):
    edits, screen = desk()
    edits.call("title_add", {"start": 0, "style": {"content": "LETS GO"}})
    assert screen.got[-1]["above"] is True


@pytest.mark.parametrize("name", ["clips_split", "clips_remove", "clip_trim", "export_start"])
def test_a_tool_that_is_not_offered_is_not_run(desk, name):
    edits, screen = desk()
    assert edits.call(name, {"clipIds": ["c1"], "time": 3})[0] == f"There is no tool called {name}." and screen.rev == 0


@pytest.mark.parametrize(("name", "args", "said"), [
    ("clip_update", {"clipId": "12", "patch": {"muted": True}}, "There is no piece 12. The video's pieces are c1."),
    ("clip_update", {}, "missing field `clipId`")])
def test_a_refusal_is_plain_and_changes_nothing(desk, name, args, said):
    edits, screen = desk()
    text, extra = edits.call(name, args)
    assert text.startswith("That was refused: ") and said in text
    # The person's words name no piece and no field.
    assert extra["said"].startswith("That was refused: ") and "c1" not in extra["said"] and "`" not in extra["said"]
    assert screen.rev == 0 and edits.steps() == 0


@pytest.mark.parametrize(("code", "said"), [
    ("sheet", "Close the Save window in the editor first"), ("export", live.MESSAGES["export"]),
    ("drag", live.MESSAGES["drag"]), ("failed", live.MESSAGES["failed"])])
def test_what_the_window_refuses_is_said_in_its_own_words(desk, code, said):
    edits, screen = desk()
    screen.next = [code]
    assert said in edits.call(*CUT3)[0]


def test_a_change_by_hand_meanwhile_is_a_refusal_and_never_tried_again(desk):
    edits, screen = desk()
    screen.by_hand()
    rev = screen.rev
    for _ in range(2):
        assert chat_tools.CHANGED in edits.call(*CUT3)[0]
    assert screen.rev == rev and edits.steps() == 0


def test_a_change_by_hand_between_two_edits_of_a_reply_stops_the_second(desk):
    edits, screen = desk()
    edits.call(*MUTE)
    screen.by_hand()
    assert chat_tools.CHANGED in edits.call(*CUT3)[0]
    assert len(pieces(screen)) == 1 and edits.steps() == 0     # Ctrl+Z would take back the person's own first


def test_a_title_added_in_the_same_reply_stops_the_cut_after_it(desk):
    edits, screen = desk()
    edits.call("title_add", {"start": 12, "style": {"content": "WOW"}})
    for name, args in (CUT3, ("clip_speed", {"clipId": "c1", "speed": 2})):
        assert 'a title that would no longer fit the picture. Say "remove the title"' in edits.call(name, args)[0]
    assert pieces(screen) == [(0.0, 20.0)]


def test_a_title_that_would_outlast_the_video_stops_the_cut(desk):
    edits, screen = desk(document(c9=words("top", 0, 12)))
    assert "last longer than the video" in edits.call("clip_speed", {"clipId": "c1", "speed": 2})[0]
    assert "last longer than the video" in edits.call("cut_out", {"from": 10})[0] and screen.rev == 0
    assert "That was refused" not in edits.call("clip_speed", {"clipId": "c1", "speed": 1.25})[0]


def test_an_animation_from_the_same_reply_is_a_step_and_stops_a_cut(desk):
    edits, screen = desk()
    screen.raw["items"]["c50"] = picture("top", 2, 3, kittyAnimation={"file": "x"})
    screen.undos.append(document())
    screen.rev += 1
    edits.window.own_tool_ran(True)
    assert edits.steps() == 1
    assert "an animation" in edits.call(*CUT3)[0]
    # With a change by hand beside it, nothing is counted and the next edit is refused.
    screen.rev += 2
    edits.window.own_tool_ran(True)
    assert chat_tools.CHANGED in edits.call("clip_update", {"clipId": "c1", "patch": {"muted": True}})[0]


def three():
    """Three pieces one after the other, each with its webcam."""
    raw = document()
    raw["items"] = {f"c{n * 2 + k}": picture(lane, *at, f"k{n}", src)
                    for n, (at, src) in enumerate((((0, 5), 0), ((5, 4), 50), ((9, 12), 90)), 1)
                    for k, lane in enumerate(("game", "cam"))}
    return raw


@pytest.mark.parametrize("sent", [{}, {"ripple": False}, {"ripple": True}])
def test_the_videos_pieces_always_close_up_whatever_the_model_sent(desk, sent):
    edits, screen = desk(three())
    for one in ids(screen):
        edits.call("clip_speed", {"clipId": one, "speed": 2, **sent})
    assert pieces(screen) == pieces(screen, "cam") == [(0.0, 2.5), (2.5, 2.0), (4.5, 6.0)]
    edits.close()
    edits, screen = desk(three())                   # one piece only, slower
    edits.call("clip_speed", {"clipId": ids(screen)[0], "speed": 0.5, **sent})
    assert pieces(screen) == [(0.0, 10.0), (10.0, 4.0), (14.0, 12.0)]


@pytest.mark.parametrize(("start", "length", "at"), [
    (20, 4, (16, 4)), (20, None, (16, 4)), (19.5, 3, (17, 3)), (18, 4, (18, 2)), (0, 60, (0, 20)), (12, 3, (12, 3))])
def test_a_title_never_makes_the_video_longer(desk, start, length, at):
    edits, screen = desk()
    text, extra = edits.call("title_add", {"start": start, "style": {"content": "BYE"},
                                           **({} if length is None else {"duration": length})})
    assert pieces(screen, "top") == [at]
    moved = at != (start, length or 4)
    assert ("doesn't get longer" in extra["said"]) is moved and json.loads(text)["done"] == extra["said"]


def test_a_title_past_the_end_is_refused(desk):
    edits, screen = desk()
    said = "That was refused: The video ends at 20 s, so a title can't start at 40 s."
    assert edits.call("title_add", {"start": 40, "style": {"content": "BYE"}}) == (said, {"said": said})
    assert screen.rev == 0


def test_a_title_without_words_is_refused_and_the_next_try_counts(desk):
    edits, screen = desk()
    good = ("title_add", {"start": 0, "style": {"content": "LETS GO"}})
    out, _ = chat([say(("title_add", {"start": 0})), say(good), say(text="I added the title.")], edits.call)
    assert out["reply"] == 'Added the title "LETS GO" from 0 to 4 s.' and screen.rev == 1
    assert edits.call("title_add", {"start": 0, "style": {"color": "#fff"}})[1]["said"].endswith(chat_tools.NO_WORDS_PLAIN)


def test_a_dub_is_called_a_dub(desk, monkeypatch):
    monkeypatch.setattr(registry, "load", lambda data_dir, project_id: {
        "kind": "clip", "project_dir": HOME, "languages": {"tl1": "es"}})
    raw = document(c9={**picture("top", 0, 20), "name": "es.wav"})
    raw["media"]["m1"]["size"] = None
    raw["items"].pop("c1"), raw["items"].pop("c2")
    view = docs.view(raw)
    dub = next(c for c in view["timelines"][0]["clips"] if c["id"] == "c9")
    assert chat_tools._named([{**dub, "kind": "audio"}], view, chat_tools.Window(
        Bridge(Screen(raw)), "D:/data", PID, {}).languages) == "a dub"


# ---- no answer in time ---------------------------------------------------------------------------

def test_a_change_that_went_in_unanswered_is_counted(desk):
    for name, args in (("cut_out", {"from": 3}), ("clip_speed", {"clipId": "c1", "speed": 2}), ("title_add", {"start": 0, "style": {"content": "GO"}}),
                       ("clip_update", {"clipId": "c1", "patch": {"volume": 0.5}})):
        edits, screen = desk()
        steps = 2 if name == "cut_out" else 1
        screen.next = ["late"] * steps
        text, extra = edits.call(name, args)
        assert extra == {"said": chat_tools.SAID_BY.get(name, chat_tools.SAID)} and edits.steps() == steps, (name, text)
        edits.close()


@pytest.mark.parametrize("hand", [False, True])
def test_a_change_with_no_answer_is_never_called_refused(desk, hand):
    edits, screen = desk()
    real = desk.bridge.apply

    def slow(*a, **kw):
        if hand:
            screen.by_hand()
        raise live.Refused("timeout")

    desk.bridge.apply = slow
    text, extra = edits.call(*CUT3)
    assert text == chat_tools.UNSURE and extra == {"said": chat_tools.UNSURE, "stop": True}
    desk.bridge.apply = real
    assert edits.call(*CUT3)[1]["stop"] is True
    assert len(pieces(screen)) == 1 and edits.steps() == 0


def test_a_server_that_ends_in_the_middle_is_not_known_either(desk, monkeypatch):
    monkeypatch.setenv("FAKE_MCP_DIE", "clips_split")
    edits, _ = desk()
    assert edits.call(*CUT3)[1] == {"said": chat_tools.UNSURE, "stop": True}


def test_a_change_that_went_in_but_cannot_be_read_says_so(desk):
    edits, screen = desk()
    real = desk.bridge.apply

    def apply(*a, **kw):
        desk.bridge.reads_fail = 1
        return real(*a, **kw)

    desk.bridge.apply = apply
    assert edits.call("title_add", {"start": 0, "style": {"content": "GO"}})[1] == {
        "said": chat_tools.UNREAD, "stop": True}
    assert screen.rev == 1


# ---- undo ----------------------------------------------------------------------------------------

def _speed_each(desk, screen=None):
    edits, screen = desk(screen or three())
    for one in ids(screen):
        edits.call("clip_speed", {"clipId": one, "speed": 2})
    assert edits.steps() == 3
    edits.close()
    return screen


def test_undo_takes_back_every_step_of_the_last_changing_reply(desk):
    start = three()
    screen = _speed_each(desk)
    between, _ = desk(screen)                       # a message that changed nothing
    between.close()
    edits, _ = desk(screen)
    text, extra = edits.call("edit_undo", {})
    assert screen.raw["items"] == start["items"] and extra == {"said": chat_tools.SAID_UNDO}
    assert edits.steps() == 0                       # no Ctrl+Z line: that would go further back
    assert chat_tools.NO_UNDO in edits.call("edit_undo", {})[0]
    edits.close()
    assert chat_tools.NO_UNDO in desk(screen)[0].call("edit_undo", {})[0]


def test_undo_in_a_reply_takes_back_its_own_steps_first(desk):
    screen = _speed_each(desk)
    edits, _ = desk(screen)
    edits.call("title_add", {"start": 0, "style": {"content": "GO"}})
    edits.call("edit_undo", {})
    assert edits.steps() == 0 and len(screen.undos) == 3


def test_undo_is_refused_after_a_change_by_hand_and_after_a_restart(desk):
    screen = _speed_each(desk)
    screen.by_hand()
    assert chat_tools.HAND_UNDO in desk(screen)[0].call("edit_undo", {})[0]


def test_an_old_revision_number_of_a_new_editor_never_matches(desk):
    screen = _speed_each(desk)
    again = Screen(copy.deepcopy(screen.raw))       # the editor started again: 0
    for _ in range(3):
        again.by_hand()
    assert again.rev == screen.rev
    edits, _ = desk(again)
    assert chat_tools.HAND_UNDO in edits.call("edit_undo", {})[0] and again.rev == 3


def test_undo_that_stops_part_way_says_how_far_it_got(desk):
    screen = _speed_each(desk)
    edits, _ = desk(screen)
    screen.next = ["", "sheet"]
    text, extra = edits.call("edit_undo", {})
    assert text.startswith("1 of 3 steps were taken back. Close the Save window") and extra["stop"] is True


def test_an_undo_with_no_answer_counts_only_when_the_project_shows_it(desk):
    screen = _speed_each(desk)
    edits, _ = desk(screen)
    screen.next = ["late"]
    assert edits.call("edit_undo", {})[1] == {"said": chat_tools.SAID_UNDO}
    edits.close()
    screen = _speed_each(desk)
    edits, _ = desk(screen)
    screen.next = ["timeout"]
    assert edits.call("edit_undo", {})[1] == {"said": chat_tools.UNSURE, "stop": True}


# ---- one message at a time, and its end ------------------------------------------------------------

def test_a_second_message_for_the_same_project_waits_its_turn(desk):
    first, screen = desk()
    assert desk(screen)[0] is None and desk.note == chat_tools.BUSY
    first.close()
    assert desk(screen)[0] is not None


def test_a_project_closed_in_the_middle_is_a_refusal(desk):
    edits, _ = desk()
    desk.bridge.screen = None
    assert chat_tools.GONE in edits.call(*CUT3)[0]


def test_the_process_ends_when_the_engine_goes_away(desk, monkeypatch, tmp_path):
    edits, _ = desk()
    edits._session._proc.stdin.close()              # what an ended engine leaves
    edits._session._proc.wait(timeout=10)
    assert edits._session.ended()


# ---- the reply (server/agent.py) -------------------------------------------------------------------

E = frozenset((*chat_tools.NAMES, "title_change", "title_remove", "edit_undo"))


def say(*calls, text=""):
    calls = [(n, a, None) for n, a in calls]
    return {"message": {"role": "assistant", "content": text}, "calls": calls, "text": text,
            "tool_message": lambda name, call_id, out: {"role": "tool", "content": out}}


class Offered:
    """The tools were offered and none was called."""

    names, facts = E, ""

    def lines(self):
        return []

    def last_ran(self):
        return set()


def chat(turns, call_tool, message="cut the first 3 seconds", editing="the tools'", judge=None, wants="edit", meant=None,
         gone=None, history=(), kinds=None, **looks):
    """One exchange with a scripted model; it says "Done." when its script is
    over. `editing` is by default the tools whose call this is."""
    asked, turns = [], list(turns)
    if editing == "the tools'":
        editing = getattr(call_tool, "__self__", None) or Offered()

    def ask(messages, tools=True):
        asked.append(copy.deepcopy(messages) if tools else "without tools")
        turn = turns.pop(0) if turns else say(text="Done.")
        if isinstance(turn, Exception):
            raise turn
        return turn

    out = agent._exchange([{"role": "system", "content": getattr(editing, "facts", "")}, *history,
                           {"role": "user", "content": message}], [], call_tool, ask, "m", editing=editing,
                          judge=judge, sort=wants if callable(wants) else lambda text, before="": wants, meant=meant, gone=gone,
                          question=agent.last_question(list(history)), kinds=kinds, **looks)
    return out, asked


CUT3 = ("cut_out", {"from": 0, "to": 3})
WHOLE = ("cut_out", {})
MUTE = ("clip_update", {"clipId": "c1", "patch": {"muted": True}})
WAS_CUT = "Cut out 0-3 s.\nThe video is now 17 s long. It was 20 s."


def test_a_cut_is_told_by_the_app_after_one_look_back(desk):
    edits, screen = desk()
    out, asked = chat([say(CUT3), say(text="I cut everything!")], edits.call)
    assert pieces(screen) == [(0.0, 17.0)] and out["reply"] == WAS_CUT
    # Its answer is not the reply, and the new length is not told: the next
    # cut's times are the old ones.
    assert "Cut out 0-3 s." in asked[2][-1]["content"] and "17" not in str(asked[2]) and len(asked) == 3
    assert out["said"][1] == {"text": chat_tools.LENGTH, "values": {"now": "17", "was": "20"}}


def test_the_same_refused_call_runs_again_after_a_change(desk):
    edits, screen = desk()
    call = ("clip_update", {"clipId": "c90", "patch": {"muted": True}})     # there from the title on
    out, _ = chat([say(call), say(("title_add", {"start": 0, "style": {"content": "GO"}})), say(call)], edits.call)
    assert not out["steps"][2]["result"].startswith(agent.SAME_REFUSED)


def test_the_same_refused_call_with_no_change_between_is_not_run_again(desk):
    edits, _ = desk()
    out, asked = chat([say(WHOLE), say(WHOLE), say(text="I can't.")], edits.call)
    assert out["steps"][1]["result"].startswith(agent.SAME_REFUSED) and out["reply"] == chat_tools.WHOLE
    assert len(asked) == 3                          # refused: no look back


def test_the_answers_to_the_model_stay_short_and_are_never_the_reply(desk):
    raw = document()
    raw["items"] = {f"c{n}": picture("game", n, 1, f"k{n}", n) for n in range(20)}
    edits, _ = desk(raw)
    calls = [("clip_update", {"clipId": f"c{n}", "patch": {"muted": True}}) for n in range(20)]
    out, asked = chat([say(*calls), say(text="I added the rain effect.")], edits.call, message="mute it")
    assert out["reply"] == "The video's sound is now off." and edits.steps() == 20
    assert sum(len(m["content"]) for m in asked[1] if m["role"] == "tool") < 1200
    edits.close()
    edits, _ = desk()
    volume = [say(("clip_update", {"clipId": "c1", "patch": {"volume": n / 10}})) for n in range(agent.MAX_TURNS)]
    out, _ = chat(volume, edits.call)
    assert out["reply"] == f"The volume is now 70% for the whole video. It was 100%.\n{agent.TOO_MANY_STEPS}"


class Http(Exception):
    def __init__(self, status):
        self.response = type("R", (), {"status_code": status})()


def test_a_model_that_fails_is_asked_once_more_and_what_was_done_is_told(desk):
    edits, _ = desk()
    out, _ = chat([say(("queue_status", {})), Http(500), say(CUT3)], lambda n, a: ("", None) if n == "queue_status" else edits.call(n, a),
                  editing=edits)
    assert out["reply"] == WAS_CUT and len(out["steps"]) == 2
    edits.close()
    edits, _ = desk()
    out, _ = chat([say(CUT3), Http(500), Http(500)], edits.call)
    assert out["reply"] == f"{WAS_CUT}\n{agent.STOPPED_AFTER}" and edits.steps() == 2
    edits.close()
    edits, _ = desk()                               # failed only in the look back: all was done
    assert chat([say(CUT3), say(text="Cut."), Http(500), Http(500)], edits.call)[0]["reply"] == WAS_CUT
    for turns, editing in (([Http(500), Http(500)], "the tools'"), ([Http(500)], None)):
        with pytest.raises(Http):
            chat(turns, edits.call, editing=editing)    # nothing changed: as before


def test_a_question_that_failed_twice_is_answered_without_the_tools(desk):
    """The model wrote the same broken call both times."""
    edits, _ = desk()
    turns = [Http(500), Http(500), say(text="It is 20 seconds long.")]
    out, asked = chat(turns, edits.call, message="how long is it?", wants="other")
    assert out["reply"] == "It is 20 seconds long." and asked[2:] == ["without tools"]
    for failed, wants in ((turns[:2], "edit"), ([Http(500), Http(400)], "other"), ([Http(500)] * 3, "other")):
        with pytest.raises(Http):
            chat(failed, edits.call, message="how long is it?", wants=wants)


# ---- what the app says was done --------------------------------------------------------------------

@pytest.mark.parametrize(("calls", "said"), [
    ([("clip_speed", {"clipId": "c2", "speed": 1.5})],
     "The speed is now 1.5x for 1 of the video's 3 pieces.\nThe video is now 19.3 s long. It was 21 s."),
    ([("clip_update", {"clipId": f"c{n}", "patch": {"volume": 0.5}}) for n in (2, 4, 6)],
     "The volume is now 50% for the whole video. It was 100%."),
    ([("clip_update", {"clipId": "c2", "patch": {"muted": True}})], "The sound is now off for 1 of the video's 3 pieces."),
    ([("cut_out", {"to": 5}), ("cut_out", {"from": 9})], "Cut out 0-5, 9-21 s.\nThe video is now 4 s long. It was 21 s."),
    ([("cut_out", {"to": 5}), ("cut_out", {"from": 5, "to": 9})], "Cut out 0-9 s.\nThe video is now 12 s long. It was 21 s."),
    ([("clip_speed", {"clipId": "c2", "speed": 2}), ("cut_out", {"to": 5})],
     "Cut out 0-5 s.\nThe video is now 16 s long. It was 21 s.")])
def test_the_app_says_what_the_project_shows_was_done(desk, calls, said):
    edits, _ = desk(three())
    out, _ = chat([say(c) for c in calls] + [say(text="Everything you asked for is done!")], edits.call)
    assert out["reply"] == said


@pytest.mark.parametrize(("name", "args", "said"), [
    ("clip_update", {"clipId": "c1", "patch": {"muted": False}}, chat_tools.WAS_MUTED[False]),
    ("clip_update", {"clipId": "c1", "patch": {"volume": 1}}, "The volume was already 100%, so it wasn't changed."),
    ("clip_speed", {"clipId": "c1", "speed": 1}, "The speed was already 1x, so it wasn't changed.")])
def test_a_change_that_changes_nothing_is_no_step_and_undo_keeps_the_persons_own(desk, name, args, said):
    edits, screen = desk()
    screen.by_hand(0)
    mine = copy.deepcopy(screen.raw["items"])
    edits.close()
    edits, _ = desk(screen)
    out, _ = chat([say((name, args)), say(text="All unmuted. Ctrl+Z takes it back.")], edits.call)
    assert out["reply"] == said and edits.steps() == 0
    edits.close()
    edits, _ = desk(screen)
    out, asked = chat([], edits.call, message="undo that", wants="undo")
    assert out["reply"] == chat_tools.NO_UNDO and screen.raw["items"] == mine and asked == []


@pytest.mark.parametrize(("name", "args", "said"), [
    ("clip_update", {"clipId": "c1", "patch": {"videoEffects": [{"id": "black_and_white"}]}}, chat_tools.NOT_SOUND),
    ("clip_update", {"clipId": "c1", "patch": {"muted": True, "nonsense": 1}}, chat_tools.NOT_SOUND),
    ("clip_update", {"clipId": "c1", "patch": {}}, chat_tools.NOT_SOUND),
    ("clip_update", {"clipId": "c1", "patch": {"volume": 1000000}}, chat_tools.NOT_VOLUME),
    ("clip_update", {"clipId": "c1", "patch": {"volume": -1}}, chat_tools.NOT_VOLUME),
    ("clip_speed", {"clipId": "c1", "speed": -2}, chat_tools.NOT_SPEED),
    ("clip_speed", {"clipId": "c1", "speed": 500}, chat_tools.NOT_SPEED)])
def test_other_settings_and_impossible_values_are_refused(desk, name, args, said):
    edits, screen = desk()
    out, _ = chat([say((name, args)), say(text="I have applied a black and white filter.")], edits.call)
    assert out["reply"] == said and screen.rev == 0


def test_only_the_volume_and_the_mute_are_offered_of_a_clips_settings():
    schema = {"properties": {"patch": {"properties": {"volume": {}, "muted": {}, "videoEffects": {}, "crop": {}}}}}
    chat_tools.only_sound(schema)
    assert set(schema["properties"]["patch"]["properties"]) == {"volume", "muted"}


# ---- "undo that" is done by the app ----------------------------------------------------------------

def test_undo_that_never_asks_the_model(desk):
    edits, screen = desk()
    chat([say(CUT3)], edits.call)
    edits.close()
    edits, _ = desk(screen)
    assert "edit_undo" not in {t["name"] for t in edits.tools}
    assert edits.last_ran() == {"cut_out"}
    out, asked = chat([say(text="Undone.")], edits.call, message="undo that", wants="undo")
    assert asked == [] and out["reply"] == chat_tools.SAID_UNDO and pieces(screen) == [(0.0, 20.0)]
    assert out["steps"] == [{"tool": "edit_undo", "arguments": {}, "result": chat_tools.SAID_UNDO}] and edits.steps() == 0


@pytest.mark.parametrize(("how", "said"), [(["", "sheet"], "1 of 2 steps were taken back. Close the Save window"),
                                           (["timeout"], chat_tools.UNSURE)])
def test_an_undo_that_is_not_whole_or_not_known_says_so(desk, how, said):
    edits, screen = desk()
    chat([say(CUT3)], edits.call)
    edits.close()
    edits, _ = desk(screen)
    screen.next = how
    assert chat([], edits.call, message="undo that", wants="undo")[0]["reply"].startswith(said)


def test_undo_and_something_more_does_both(desk):
    edits, screen = desk()
    chat([say(MUTE)], edits.call)
    edits.close()
    edits, _ = desk(screen)
    out, asked = chat([say(("title_add", {"start": 0, "style": {"content": "GO"}}))], edits.call,
                      message="undo that and add a title that says GO", wants="undo_more")
    assert out["reply"] == f'{chat_tools.SAID_UNDO}\nAdded the title "GO" from 0 to 4 s.' and edits.steps() == 1
    assert "taken back already" in asked[0][-1]["content"] and not screen.raw["items"]["c1"].get("sound")


def test_undo_never_reaches_back_past_a_change_somewhere_else(desk):
    edits, screen = desk()
    chat([say(MUTE)], edits.call)
    edits.close()
    edits, _ = desk(screen)
    posted = [{"role": "assistant", "content": "x", "steps": [{"tool": "publish_when_ready", "ok": True}]}]
    muted = [{"role": "assistant", "content": "x", "steps": [{"tool": "clip_update", "ok": True}]}]
    assert agent.undo_elsewhere(muted + posted, edits) and not agent.undo_elsewhere(posted + muted, edits)
    assert not agent.undo_elsewhere([], edits)
    edits.window.own_tool_ran(True, "add_animation")            # on another clip: this project is as it was
    edits.close()
    assert desk(screen)[0].last_ran() == set()


@pytest.mark.parametrize(("answers", "elsewhere", "wants"), [
    (['{"wants": "edit"}'], False, "edit"), (['```json\n{"wants":"other"}```'], False, "other"), (["edit"], False, None),
    (['{"wants": "undo"}', '{"kind": "undo"}'], False, "undo"),
    (['{"wants": "undo"}', '{"kind": "undo_and_more"}'], False, "undo_more"),
    (['{"wants": "undo"}', '{"kind": "question"}'], False, "other"),       # "how do I undo?"
    (['{"wants": "undo"}', '{"kind": "no_undo"}'], False, "edit"),
    (['{"wants": "undo"}', "hm"], False, None),
    (['{"wants": "undo"}'], True, "other")])            # the last change was a post, not the video
def test_what_a_message_asks_of_the_video(answers, elsewhere, wants):
    left = list(answers)
    assert agent.sort_message("undo that", lambda prompt, shape: left.pop(0), elsewhere) == wants and left == []


def test_a_failed_sorting_goes_on_as_an_ordinary_message(desk):
    edits, _ = desk()

    def broken(text):
        raise OSError("no answer")

    out = agent._exchange([{"role": "user", "content": "mute it"}], [], edits.call, lambda m: say(text="Muted."), "m",
                          editing=edits, sort=broken)
    assert out["reply"].startswith(agent.NOTHING_CHANGED_LINE)


def test_the_chat_so_far_tells_edits_in_one_line_and_not_as_talk():
    history = [{"role": "user", "content": "how long is it?"}, {"role": "assistant", "content": "20 s.", "steps": []},
               {"role": "user", "content": "mute it"},
               {"role": "assistant", "content": "The sound is off.", "steps": [{"tool": "clip_update", "ok": True}]},
               {"role": "user", "content": "zoom in"},
               {"role": "assistant", "content": agent.NOTHING_CHANGED_LINE, "steps": []},
               {"role": "user", "content": "make it better"}, {"role": "assistant", "content": "What should I change?"}]
    kept, line = agent.fold_edits(history, E)
    assert [m["content"] for m in kept] == ["how long is it?", "20 s.", "make it better", "What should I change?"]
    assert '"mute it" (The sound is off.)' in line and "zoom" not in line
    assert agent.fold_edits(history[:2], E) == (history[:2], "")


# ---- what the model says ---------------------------------------------------------------------------

def test_a_part_left_out_is_done_after_one_look_back(desk):
    edits, _ = desk()
    out, asked = chat([say(CUT3), say(text="I cut it and muted it."), say(MUTE)], edits.call,
                      message="cut the first 3 seconds and mute it")
    assert out["reply"] == f"{WAS_CUT}\nThe video's sound is now off." and len(asked) == 4


def test_the_look_back_never_cuts_the_same_stretch_a_second_time(desk):
    """gemma4:e4b cut "10 to 15" again, in the times after the first cut."""
    edits, screen = desk()
    out, _ = chat([say(CUT3), say(text="Cut."), say(CUT3)], edits.call)
    assert out["reply"] == WAS_CUT and pieces(screen) == [(0.0, 17.0)] and edits.steps() == 2
    assert out["steps"][1]["result"] == chat_tools.CUT_ALREADY


def test_cuts_that_leave_nothing_are_all_taken_back_and_asked_again(desk):
    """"Keep only 4 to 9" came as 4 to 9, 0 to 4 and 9 to the end."""
    a, b, c = (("cut_out", {"from": x, "to": y}) for x, y in ((4, 9), (0, 4), (9, 20)))
    edits, screen = desk()
    before = copy.deepcopy(screen.raw["items"])
    out, asked = chat([say(MUTE, a, b, c), say(text="Done.")], edits.call, message="keep only 4 to 9")
    assert out["reply"] == f"The video's sound is now off.\n{chat_tools.NOTHING_LEFT_PLAIN}" and edits.steps() == 1
    assert chat_tools.NOTHING_LEFT in str(asked[1]) and pieces(screen) == [(0, 20)]
    edits.call("edit_undo", {})
    assert screen.raw["items"] == before
    edits.close()
    edits, screen = desk()
    out, _ = chat([say(a, b, c), say(b, c)], edits.call, message="keep only 4 to 9")
    assert out["reply"] == "Cut out 0-4, 9-20 s.\nThe video is now 5 s long. It was 20 s." and pieces(screen) == [(0, 5)]
    edits.close()
    edits, screen = desk()
    for call in (a, b):
        edits.call(*call)
    screen.next = ["", "drag"]
    assert edits.call(*c)[1] == {"said": chat_tools.HALF_BACK, "stop": True}


def test_a_stretch_they_want_to_keep_is_not_cut(desk):
    """The part the message names is read once, before anything changes."""
    looks = []

    def meant(*asked):
        looks.append(asked)
        return True, [(4, 9)]

    keep, a, b = (("cut_out", args) for args in ({"from": 4, "to": 9}, {"to": 4}, {"from": -11}))
    edits, screen = desk()
    out, asked = chat([say(keep), say(a, b)], edits.call, message="keep only 4 to 9", meant=meant)
    assert out["reply"] == "Cut out 0-4, 9-20 s.\nThe video is now 5 s long. It was 20 s." and pieces(screen) == [(0, 5)]
    assert looks == [("keep only 4 to 9", "", 20)]
    assert chat_tools.KEEP_IT.format(parts="4 to 9 s", rest="0 to 4 s and 9 to 20 s") in str(asked[1])
    edits.close()
    edits, screen = desk()
    out, _ = chat([say(keep), say(text="I cut it.")], edits.call, message="keep only 4 to 9", meant=meant)
    assert out["reply"] == chat_tools.WHICH_PART.format(part="the part from 4 to 9 seconds") and screen.rev == 0
    # An answer that can't be read, and a failed look, hold nothing back.
    for look in (lambda *a: None, lambda *a: 1 / 0):
        edits.close()
        edits, screen = desk()
        assert chat([say(keep)], edits.call, meant=look)[0]["reply"].startswith("Cut out 4-9 s.")


def test_the_other_side_of_the_cut_is_not_cut(desk):
    """"Chop off the last 5 seconds" came as 0 to 15 of 20."""
    for first in ({"to": 15}, {"to": 20}):              # or as the whole video
        edits, screen = desk()
        out, asked = chat([say(("cut_out", first)), say(("cut_out", {"from": 15}))], edits.call,
                          message="chop off the last 5 seconds", meant=lambda *a: (False, [(15, 20)]))
        assert out["reply"] == "Cut out 15-20 s.\nThe video is now 15 s long. It was 20 s." and pieces(screen) == [(0, 15)]
        assert chat_tools.NOT_MEANT.format(parts="15 to 20 s") in str(asked[1])
        edits.close()


def test_a_part_read_the_wrong_way_round_is_asked_about(desk):
    """"Cut everything but the last 5 seconds" was read as the last 5 to cut:
    the model's right cut was refused, and it was told to cut those 5."""
    message, right = "cut everything but the last 5 seconds", ("cut_out", {"to": 15})
    question = 'That cut wasn\'t made yet. Say "cut the last 5 seconds" or "keep only the last 5 seconds".'
    looks = []

    def gone(*asked):
        looks.append(asked)
        return False                    # what is left, so not what the first look said

    edits, screen = desk()
    out, asked = chat([say(MUTE), say(right)], edits.call, message=message, meant=lambda *a: (False, [(15, 20)]), gone=gone)
    assert out["reply"] == f"The video's sound is now off.\n{question}" and len(asked) == 2 and pieces(screen) == [(0, 20)]
    assert looks == [(message, "", "the last 5 seconds")] and [agent._refused(s) for s in out["steps"]] == [False, True]
    # The line stays in the chat while it is the last thing said there.
    history = [{"role": "user", "content": message}, {"role": "assistant", "content": f"{out['reply']}\n\nCtrl+Z takes it back.",
                                                      "steps": [{"tool": s["tool"], "ok": not agent._refused(s)} for s in out["steps"]]}]
    assert agent.fold_edits(history, E) == (history, "") and question in agent.last_question(history)
    kept, told = agent.fold_edits([*history, *history[:1]], E)
    assert kept == history[:1] and "sound is now off" in told and "wasn't made yet" not in told
    # What it says to write is read without it.
    read = []
    out, _ = chat([say(right)], edits.call, message="keep only the last 5 seconds", history=history, gone=gone,
                  meant=lambda *a: read.append(a) or (True, [(15, 20)]))
    assert out["reply"].startswith("Cut out 0-15 s.") and read == [("keep only the last 5 seconds", "", 20)] and len(looks) == 1
    edits.close()
    edits, screen = desk()
    out, _ = chat([say(("cut_out", {"from": 15}))], edits.call, message="cut the last 5 seconds", history=history, gone=gone,
                  meant=lambda *a: (False, [(15, 20)]))
    assert out["reply"].startswith("Cut out 15-20 s.") and len(looks) == 1


ASKED_ABOUT = [{"role": "user", "content": "cut everything but the last 5 seconds"},
               {"role": "assistant", "content": chat_tools.WHICH_PART.format(part="the last 5 seconds"),
                "steps": [{"tool": "cut_out", "ok": False}]}]
LAST5 = {"meant": lambda *a: (False, [(15, 20)]), "gone": lambda *a: False}        # read the wrong way round


def test_the_same_words_again_never_make_the_other_cut(desk):
    """Instead of an answer: the looks still differ, and it isn't said twice."""
    edits, screen = desk()
    out, asked = chat([say(("cut_out", {"to": 15})), say(("cut_out", {"from": 15}))], edits.call, history=ASKED_ABOUT,
                      message="cut everything but the last 5 seconds", **LAST5)
    assert out["reply"] == chat_tools.NOT_MEANT_PLAIN and len(asked) == 1 and screen.rev == 0


@pytest.mark.parametrize("words", ["everything else", "never mind"])
def test_an_answer_that_names_no_part_gets_the_line_once_more(desk, words):
    """gemma4:e4b took "everything else" for the part to go as often as not."""
    edits, screen = desk()
    out, asked = chat([say(("cut_out", {"from": 15}), MUTE)], edits.call, message=words, wants="other", history=ASKED_ABOUT,
                      meant=lambda *a: (False, [(15, 20)]))
    assert out["reply"] == ASKED_ABOUT[1]["content"] and len(asked) == 1 and screen.rev == 0 and not out["steps"]
    out, _ = chat([say(text="Okay, it stays.")], edits.call, message=words, wants="other", history=ASKED_ABOUT)
    assert out["reply"] == "Okay, it stays." and screen.rev == 0


def test_an_answered_question_is_over(desk):
    """Once its answer had changed the video, that exchange left the chat, and
    the question above it was the last one again: a question about the video
    cut it, and the second look was off for good."""
    answered = [*ASKED_ABOUT, {"role": "user", "content": "keep only the last 5 seconds"},
                {"role": "assistant", "content": "Cut out 0-15 s.", "steps": [{"tool": "cut_out", "ok": True}]}]
    assert agent.last_question(answered) == "" and agent.fold_edits(answered, E)[0] == []
    edits, screen = desk()
    out, _ = chat([say(("cut_out", {"from": 5, "to": 8})), say(text="A dog runs past.")], edits.call, wants="other",
                  message="what happens between 5 and 8 seconds?", history=answered)
    assert out["reply"] == "A dog runs past." and screen.rev == 0
    out, _ = chat([say(("cut_out", {"to": 15})), say(("cut_out", {"from": 15}))], edits.call, history=answered,
                  message="everything but the last 5 seconds can go", **LAST5)
    assert out["reply"] == ASKED_ABOUT[1]["content"] and screen.rev == 0


def test_a_cut_that_is_partly_right_is_asked_about(desk):
    """One of the two has an edge wrong, and the second look can't tell which."""
    looks = []
    edits, screen = desk()
    out, _ = chat([say(("cut_out", {"from": 12}))], edits.call, message="chop off the last 5 seconds",
                  meant=lambda *a: (False, [(15, 20)]), gone=lambda *a: looks.append(a) or True)
    assert out["reply"] == ASKED_ABOUT[1]["content"] and len(looks) == 1 and screen.rev == 0


EXCEPT8 = "everything except the first 8 seconds can go"


def test_a_cut_that_fits_a_part_read_the_wrong_way_round_is_not_made(desk):
    """The first look and the model made the same mistake: those 8 went."""
    looks = []
    for cut in ({"to": 8}, {"from": 8}):                    # the opposite one, and the right one
        edits, screen = desk()
        out, asked = chat([say(("cut_out", cut))], edits.call, message=EXCEPT8, meant=lambda *a: (False, [(0, 8)]),
                          gone=lambda *a: looks.append(a) or False)
        assert out["reply"] == chat_tools.WHICH_PART.format(part="the first 8 seconds") and screen.rev == 0 and len(asked) == 1
        edits.close()
    assert looks == [(EXCEPT8, "", "the first 8 seconds")] * 2


@pytest.mark.parametrize("second", [lambda *a: False, lambda *a: None, lambda *a: 1 / 0])
def test_a_cut_that_fits_is_made_when_the_second_look_agrees_or_fails(desk, second):
    """And it is asked once for all the cuts of a reply."""
    looks = []
    edits, screen = desk()
    out, _ = chat([say(("cut_out", {"from": 8}))], edits.call, message=EXCEPT8, meant=lambda *a: (True, [(0, 8)]), gone=second)
    assert out["reply"].startswith("Cut out 8-20 s.") and pieces(screen) == [(0, 8)]
    edits.close()
    edits, screen = desk()
    out, _ = chat([say(("cut_out", {"to": 2}), ("cut_out", {"from": 18}))], edits.call, message="remove the first and the last 2 seconds",
                  meant=lambda *a: (False, [(0, 2), (18, 20)]), gone=lambda *a: looks.append(a) or True)
    assert out["reply"].startswith("Cut out 0-2, 18-20 s.") and len(looks) == 1


@pytest.mark.parametrize("read_as", [True, False])
@pytest.mark.parametrize(("parts", "part"), [
    ([(0, 8)], "the first 8 seconds"), ([(15, 20)], "the last 5 seconds"), ([(4, 9.5)], "the part from 4 to 9.5 seconds"),
    ([(6.5, 19)], "the part from 6.5 to 19 seconds"), ([(3, 19.92)], "the part after 3 seconds"),
    ([(0, 2), (18, 20)], "the first 2 seconds and the last 2 seconds")])
def test_what_the_line_says_to_write_is_taken_as_it_stands(desk, parts, part, read_as):
    """Neither look turns it round: the line is never the answer to itself."""
    def never(*_):
        raise AssertionError("asked")

    rest = agent.rest_of(parts, 20)
    for written, takes, others in ((f"cut {part}", parts, rest), (f'"Keep  only {part}."', rest, parts)):
        history = [{"role": "user", "content": EXCEPT8}, {"role": "assistant", "content": chat_tools.WHICH_PART.format(part=part)}]
        for before in ((), history):
            edits, screen = desk()
            calls = [say(*(("cut_out", {"from": a, "to": b}) for a, b in some)) for some in (others, takes)]
            out, asked = chat(calls, edits.call, message=written, history=before, meant=lambda *a: (read_as, parts), gone=never)
            assert out["reply"].startswith(f"Cut out {', '.join(f'{a:g}-{b:g}' for a, b in takes)} s."), out["reply"]
            edits.close()


@pytest.mark.parametrize("message", ["cut everything but the last 5 seconds", "keep the last 5 seconds", "cut the last 4 seconds",
                                     "cut the last 5 seconds and mute it", "don't cut the last 5 seconds", ""])
def test_other_words_than_the_lines_are_looked_at(message):
    assert agent._offered(message, "the last 5 seconds") is None


def test_the_line_never_names_times_from_before_a_change(desk):
    """The first part was read alone: the second is told as not cut, without
    "so it wasn't cut" under a cut that was made."""
    edits, screen = desk()
    out, _ = chat([say(CUT3), say(("cut_out", {"from": 10}))], edits.call, message="cut the first 3 and all after 10",
                  meant=lambda *a: (False, [(0, 3)]), gone=lambda *a: True)
    assert out["reply"] == f"{WAS_CUT}\n{chat_tools.NOT_MEANT_MORE}" and pieces(screen) == [(0, 17)]


@pytest.mark.parametrize(("second", "put_right"), [(lambda *a: True, True), (lambda *a: None, False), (lambda *a: 1 / 0, False)])
def test_a_cut_both_looks_call_wrong_is_put_right(desk, second, put_right):
    """When the second one can't be read or fails, which of the two is wrong isn't known."""
    edits, screen = desk()
    out, _ = chat([say(("cut_out", {"to": 15})), say(("cut_out", {"from": 15}))], edits.call,
                  message="chop off the last 5 seconds", meant=lambda *a: (False, [(15, 20)]), gone=second)
    assert out["reply"].startswith("Cut out 15-20 s.") if put_right else out["reply"] == ASKED_ABOUT[1]["content"]
    assert pieces(screen) == [(0, 15 if put_right else 20)]


def test_two_ends_read_as_what_lies_between_them_are_asked_about(desk):
    """"Remove the first and the last 2 seconds" was read as from 2 to the
    last 2: both right cuts were refused, and the middle was cut."""
    edits, screen = desk()
    ends = say(("cut_out", {"to": 2}), ("cut_out", {"from": 18}))
    out, _ = chat([ends, say(("cut_out", {"from": 2, "to": 18}))], edits.call,
                  message="remove the first and the last 2 seconds", meant=lambda *a: (False, [(2, 18)]), gone=lambda *a: False)
    assert out["reply"] == chat_tools.WHICH_PART.format(part="the first 2 seconds and the last 2 seconds")
    assert screen.rev == 0


def test_several_parts_are_cut_and_nothing_else(desk):
    """Read as the two they are, both go through, and the middle doesn't."""
    ends, middle = (("cut_out", {"to": 2}), ("cut_out", {"from": 18})), ("cut_out", {"from": 2, "to": 18})
    for first, sent_back in ((say(*ends), False), (say(middle), True)):
        edits, screen = desk()
        out, asked = chat([first, say(*ends)], edits.call, message="remove the first and the last 2 seconds",
                          meant=lambda *a: (False, [(0, 2), (18, 20)]), gone=lambda *a: True)
        assert out["reply"].startswith("Cut out 0-2, 18-20 s.") and pieces(screen) == [(0, 16)]
        assert (chat_tools.NOT_MEANT.format(parts="0 to 2 s and 18 to 20 s") in str(asked[1])) is sent_back
        edits.close()
    edits, screen = desk()
    seen = []
    out, _ = chat([say(middle)], edits.call, message="keep the first and the last 2 seconds",
                  meant=lambda *a: (False, [(0, 2), (18, 20)]), gone=lambda *a: seen.append(a[2]) or False)
    assert seen == ["the first 2 seconds and the last 2 seconds"] and screen.rev == 0
    assert out["reply"] == chat_tools.WHICH_PART.format(part="the first 2 seconds and the last 2 seconds")


LAST6, KEEPS6 = "everything except the last 6 seconds can go", {"meant": lambda *a: (True, [(14, 20)]), "gone": lambda *a: False}


@pytest.mark.parametrize("read", [KEEPS6, {"meant": lambda *a: (False, [(0, 14)]), "gone": lambda *a: True}])
def test_a_cut_shorter_than_what_was_asked_is_made_whole(desk, read):
    """Of 17.4 s the last 6 should stay, the model cut 7.4, and 10 stayed."""
    edits, screen = desk()
    out, _ = chat([say(("cut_out", {"to": 7.42}))], edits.call, message=LAST6, **read)
    assert out["reply"].startswith("Cut out 0-14 s.") and pieces(screen) == [(0, 6)]


ENDS34 = {"message": "cut the first 3 and the last 4 seconds", "meant": lambda *a: (False, [(0, 3), (16, 20)]),
          "gone": lambda *a: True}
LAST4 = ("cut_out", {"from": 16, "to": 20})
SHORTER = ("cut_out", {"from": 13, "to": 17})      # the last 4 of the 17 s it is after the first cut


@pytest.mark.parametrize("calls", [[say(CUT3, LAST4)], [say(CUT3), say(LAST4)], [say(CUT3), say(SHORTER)], [say(LAST4), say(CUT3)],
                                   [say(CUT3, ("cut_out", {"from": 9, "to": 13})), say(LAST4)], [say(CUT3, CUT3), say(LAST4)],
                                   [say(CUT3, LAST4, SHORTER)], [say(("cut_out", {"to": 2}), ("cut_out", {"from": 17}))]])
def test_two_parts_are_cut_one_call_each(desk, calls):
    """The model's second cut had the shorter video's times: only the first
    part went, and the reply said the second wasn't clear."""
    edits, screen = desk()
    out, _ = chat(calls, edits.call, **ENDS34)
    assert out["reply"] == "Cut out 0-3, 16-20 s.\nThe video is now 13 s long. It was 20 s."
    assert pieces(screen) == [(0, 13)] and edits.steps() == 4


def test_a_call_never_takes_the_part_that_is_left(desk):
    """"Cut 3 to 5 and add a title that says GO from 8 to 10" was read as two
    parts to cut: only the model knows that 8 to 10 is none."""
    title = ("title_add", {"start": 8, "duration": 2, "style": {"content": "GO"}})
    for more in ([title], [("cut_out", {"from": 3, "to": 5}), title]):
        edits, screen = desk()
        out, _ = chat([say(("cut_out", {"from": 3, "to": 5}), *more)], edits.call, gone=lambda *a: True,
                      message="cut 3 to 5 and add a title that says GO from 8 to 10", meant=lambda *a: (False, [(3, 5), (8, 10)]))
        assert out["reply"].splitlines()[0] == "Cut out 3-5 s." and "wasn't" not in out["reply"] and 'title "GO"' in out["reply"]
        assert pieces(screen) == [(0, 3), (3, 15)] and [s["result"] for s in out["steps"]][1:-1] == [chat_tools.CUT_ALREADY] * (len(more) - 1)
        edits.close()


def test_a_second_part_said_in_words_is_not_guessed(desk):
    """Its time can't be checked against the message: it is told, and what
    else they asked for is done."""
    edits, screen = desk()
    out, _ = chat([say(CUT3), say(SHORTER, MUTE)], edits.call, **{**ENDS34, "message": "cut the first three and the last four seconds, mute it"})
    assert out["reply"] == f"{WAS_CUT}\nThe video's sound is now off.\n{chat_tools.NOT_MEANT_MORE}" and pieces(screen) == [(0, 17)]


def test_everything_beside_a_part_to_keep_goes_at_the_first_call(desk):
    edits, screen = desk()
    out, _ = chat([say(("cut_out", {"to": 3.5}), ("cut_out", {"from": 9}))], edits.call, message="keep only 4 to 9",
                  meant=lambda *a: (True, [(4, 9)]), gone=lambda *a: False)
    assert out["reply"] == "Cut out 0-4, 9-20 s.\nThe video is now 5 s long. It was 20 s." and pieces(screen) == [(0, 5)]
    assert [s["result"] for s in out["steps"]] == [chat_tools.SAID_BY["cut_out"]] * 2 + [chat_tools.ALL_CUT]


def test_a_time_that_was_read_wrong_is_the_models(desk):
    edits, screen = desk()
    out, _ = chat([say(("cut_out", {"from": 14}))], edits.call, message="coupe les 6 dernieres secondes",
                  meant=lambda *a: (False, [(15, 20)]), gone=lambda *a: True)
    assert out["reply"].startswith("Cut out 14-20 s.") and pieces(screen) == [(0, 14)]
    whole = 21.92           # where that second is 1.0000000000000018: it got the line, for "the last 5"
    assert agent.wrong_side((False, [(whole - 5, whole)]), 15.92, whole) == ""


@pytest.mark.parametrize("raw", [document, lambda: captioned()])
def test_a_cut_by_the_times_of_the_message_is_the_one_made_by_hand(desk, raw):
    """Captions and the linked pieces of a gaming clip included."""
    left = []
    for by_hand in (True, False):
        edits, screen = desk(Screen(raw()))
        end = sum(length for _, length in pieces(screen))
        if by_hand:
            assert all(edits.call(*one)[1]["said"] == chat_tools.SAID_BY["cut_out"] for one in (CUT3, ("cut_out", {"from": end - 4})))
        else:
            chat([say(("cut_out", {"to": 2.5})), say(("cut_out", {"from": end - 6.5, "to": end - 3}))], edits.call,
                 **{**ENDS34, "meant": lambda *a, end=end: (False, [(0, 3), (end - 4, end)])})
        assert sum(length for _, length in pieces(screen)) == pytest.approx(end - 7)
        left.append(sorted((c["kind"], c["trackId"], round(c["start"], 3), round(c["duration"], 3), round(c.get("sourceStart") or 0, 3))
                           for c in docs.view(screen.raw)["timelines"][0]["clips"]))
        edits.close()
    assert left[0] == left[1]


def test_a_cut_after_a_right_one_adds_no_word(desk):
    edits, screen = desk()
    out, _ = chat([say(CUT3), say(("cut_out", {"from": 3}))], edits.call, meant=lambda *a: (False, [(0, 3)]), gone=lambda *a: True)
    assert out["reply"] == WAS_CUT and out["steps"][1]["result"] == chat_tools.ALL_CUT


def test_the_same_wrong_cut_again_ends_in_the_line(desk):
    """The person got "say it with times", after 20 to 40 seconds."""
    line = chat_tools.WHICH_PART.format(part="the last 6 seconds")
    wrong = ("cut_out", {"from": 14})
    for read in (KEEPS6, {"meant": lambda *a: (False, [(0, 14)]), "gone": lambda *a: True}):
        edits, screen = desk()
        out, asked = chat([say(wrong, wrong), say(wrong)], edits.call, message=LAST6, **read)
        assert out["reply"] == line and len(asked) == 2 and screen.rev == 0
        edits.close()


def test_a_part_that_cannot_be_cut_is_told_and_the_others_are_cut(desk):
    edits, screen = desk()
    screen.next = ["", "", "", "sheet"]
    out, _ = chat([say(CUT3, LAST4)], edits.call, **ENDS34)
    assert out["reply"].startswith(WAS_CUT) and "Nothing was cut." in out["reply"] and pieces(screen) == [(0, 17)]
    # Refused first and cut after all: only that it was cut. (The line's own
    # words have both parts cut at the first call.)
    edits.close()
    edits, screen = desk()
    screen.next = ["", "", "", "sheet"]
    out, _ = chat([say(CUT3, LAST4)], edits.call, **{**ENDS34, "message": "cut the first 3 seconds and the last 4 seconds"})
    assert out["reply"] == "Cut out 0-3, 16-20 s.\nThe video is now 13 s long. It was 20 s." and len(out["steps"]) == 3


@pytest.mark.parametrize(("message", "goes", "cut", "by"), [
    ("cut the first 3 seconds", [(0, 3)], (0, 3), "app"), ("cut the first three seconds", [(0, 3)], (0, 3), "app"),
    ("cut the first three seconds", [(0, 3)], (0, 2), ""), ("everything except the last 6 can go", [(0, 14)], (0, 7.4), "app"),
    ("cut the last 6", [(14, 20)], (14, 20), "app"), ("coupe les 6 dernieres secondes", [(15, 20)], (14, 20), "model"),
    ("cut out 5 to 8 and 12 to 14", [(5, 8), (12, 14)], (5, 8), "app"),
    ("cut out 5 to 8 and 12 to 14", [(5, 14)], (5, 8), "model"),        # read as one: never all of it
    ("cut the first 3 and the last five", [(0, 3), (15, 20)], (0, 3), "app"),
    ("cut the first 3 and the last 4", [(16, 20), (0, 3)], (16, 17), "app"),    # 17 is 3 from the end by chance
    ("cut the first two and the last two seconds", [(0, 2), (18, 20)], (0, 2), "app"),
    ("cut 0:05 to 0:09", [(5, 9)], (5, 9), "app"), ("cut from 2,5 to 7", [(2.5, 7)], (3, 7), "app"),
    ("cut from 0 to 5,5", [(0, 5.5)], (0, 5), "app"), ("cut the first 1:10", [(0, 70)], (0, 10), "app"),
    ("cut all after 0.2 minutes", [(12, 20)], (13, 20), "app")])
def test_who_makes_the_cut(message, goes, cut, by):
    whole = 100 if "1:10" in message else 20
    assert agent.who_cuts(goes[:1], goes, *cut, whole, agent._seconds_said(message)) == by


# ---- no video open ---------------------------------------------------------------------------------

LISTS = f"{agent.EDITOR_PLACE}, on its list of projects; no clip is open"


@pytest.mark.parametrize(("place", "none"), [("", True), ("the Dashboard", True), ("the Clips page, with clip 12 of video abc open", True),
                                             (LISTS, True), (PLACE, False), (f"{agent.EDITOR_PLACE}, opening a project; no clip is open yet", False),
                                             (f"{agent.EDITOR_PLACE}, editing the whole video abc; no single clip is open", False)])
def test_where_no_video_is_open(place, none):
    assert agent.no_video_open(place) is none


def without_editor(turns, message="cut the first 3 seconds", wants="edit", result="", shut=True, **more):
    asked, turns = [], list(turns)

    def sort(text, before=""):
        asked.append((text, before))
        return wants if not isinstance(wants, Exception) else 1 / 0

    out = agent._exchange([{"role": "system", "content": "s"}, {"role": "user", "content": message}], [], lambda n, a: (result, None),
                          lambda m, tools=True: turns.pop(0), "m", sort=sort, shut=shut, **more)
    return out, asked


@pytest.mark.parametrize("message", ["cut the first 3 seconds", "mute it"])
def test_a_reply_without_an_open_video_says_what_to_do(message):
    """8 of 8 said "I cannot cut the beginning of the video", never why."""
    out, asked = without_editor([say(text="I cannot do that.")], message)
    assert out["reply"] == f"I cannot do that.\n{agent.OPEN_FIRST}" and asked == [(message, "")]
    assert [x["text"] for x in out["said"]] == ["I cannot do that.", agent.OPEN_FIRST]
    # A tool that only looks, and one there isn't, did nothing about it either.
    for name, result in (("list_clips", "Clip 1"), ("cut_video", "There is no tool called cut_video.")):
        out, _ = without_editor([say((name, {})), say(text="I cannot do that.")], message, result=result)
        assert out["reply"].endswith(agent.OPEN_FIRST)
    # Once the clip is open, that exchange doesn't teach the model to refuse.
    history = [{"role": "user", "content": message}, {"role": "assistant", "content": out["reply"]}]
    assert agent.fold_edits(history, E) == ([], "")


@pytest.mark.parametrize(("name", "result"), [("add_animation", "Added the rain."), ("add_animation", "That was refused: no."),
                                              ("queue_video", "Queued."), ("schedule_clips_plan", "The plan.")])
def test_a_reply_that_did_something_gets_no_such_line(name, result):
    out, asked = without_editor([say((name, {})), say(text="Here it is."), say(text="Here it is.")], "add rain to my last clip", result=result)
    assert agent.OPEN_FIRST not in out["reply"] and "said" not in out and asked == []


@pytest.mark.parametrize("more", [{"wants": "other"}, {"wants": "undo"}, {"wants": None}, {"wants": ValueError()}, {"shut": False}])
def test_a_question_or_an_open_video_gets_no_such_line(more):
    out, asked = without_editor([say(text="You have 14.")], "how many clips do I have?", **more)
    assert out["reply"] == "You have 14." and "said" not in out and len(asked) == ("shut" not in more)


def with_question(together):
    return lambda text, asked_back="": together if asked_back else "other"


def fails_with_question(text, asked_back=""):
    return 1 / 0 if asked_back else "other"


@pytest.mark.parametrize(("wants", "before", "runs"), [
    ("other", "The video is 20 s long.", False), ("other", "", False), ("edit", "", True), (None, "", True),
    (with_question("edit"), "Which part should I cut?", True), (with_question("other"), "Anything else?", False),
    (with_question(None), "Anything else?", True), (fails_with_question, "Anything else?", True)])       # as before
def test_a_message_that_asks_for_no_change_changes_nothing(desk, wants, before, runs):
    """"What happens between 5 and 8 seconds?" cut all the rest away."""
    edits, screen = desk()
    history = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": before}] if before else []
    out, asked = chat([say(("cut_out", {"from": 5, "to": 8}), MUTE), say(text="A dog runs past.")], edits.call, wants=wants,
                      message="what happens between 5 and 8 seconds?", history=history)
    assert bool(screen.rev) is bool(out["steps"]) is runs and chat_tools.NOT_ASKED not in out["reply"]
    if not runs:
        assert out["reply"] == "A dog runs past." and str(asked[1]).count(chat_tools.NOT_ASKED) == 2


@pytest.mark.parametrize(("part", "words"), [
    ((26.92, 31.92), "the last 5 seconds"), ((12, 31.92), "the part after 12 seconds"), ((29.42, 31.92), "the last 2.5 seconds"),
    ((0, 6), "the first 6 seconds"), ((30.92, 31.92), "the last second"), ((4, 9.5), "the part from 4 to 9.5 seconds")])
def test_a_part_in_a_persons_words(part, words):
    assert agent.in_words(*part, 31.92) == words


def test_several_parts_in_a_persons_words():
    assert [agent._and(list("abc"[:n])) for n in (1, 2, 3)] == ["a", "a and b", "a, b and c"]


@pytest.mark.parametrize(("answer", "is_gone"), [
    ('{"part": "gone"}', True), ('{"part": "left"}', False), ('{"part": "both"}', None), ("hm", None), (None, None)])
def test_the_second_question_about_a_part(answer, is_gone):
    got = []
    assert agent.part_gone("all but that", "Which?", "the last 5 seconds", lambda p, shape: got.append(p) or answer) is is_gone
    assert "one part of the video: the last 5 seconds." in got[0][0]["content"] and "Which?" in got[0][1]["content"]


@pytest.mark.parametrize(("named", "cut", "wrong"), [
    ((True, (4, 9)), (4, 9), "all"), ((True, (4, 9)), (0, 9), "some"), ((True, (4, 9)), (6, 7), "all"), ((True, (4, 9)), (0, 4.1), ""),
    ((True, (4, 9)), (9, 20), ""), ((True, (0, 2), (18, 20)), (2, 18), ""), ((True, (0, 2), (18, 20)), (2, 20), "some"),
    ((False, (15, 20)), (0, 15), "all"), ((False, (0, 3)), (3, 20), "all"), ((False, (4, 9)), (4, 9), ""),
    ((False, (5, 8)), (12, 14), "all"), ((False, (5, 14)), (5, 8), ""), ((False, (5, 5.2)), (5, 5.2), ""),
    ((False, (0, 2), (18, 20)), (0, 2.2), ""), ((False, (0, 2), (18, 20)), (18, 20), ""),
    ((False, (0, 2), (18, 20)), (2, 18), "all"), ((False, (0, 2), (18, 20)), (0, 20), "some"), ((False, (3, 8)), (3, 8), ""),
    # A second more, of a part of 4 seconds or longer: "les 6 dernieres secondes" was read as 5.
    ((False, (15, 20)), (14, 20), ""), ((False, (15, 20)), (13.5, 20), "some"), ((False, (0, 1)), (0, 2), "some")])
def test_which_cut_is_on_the_wrong_side(named, cut, wrong):
    assert agent.wrong_side((named[0], list(named[1:])), *cut) == wrong


@pytest.mark.parametrize(("answer", "named"), [
    ((True, (4, 9)), [(4, 9)]), ((False, (15, 99)), [(15, 20)]), ((False, (-5, 0)), [(15, 20)]), ((True, (-8, -2)), [(12, 18)]),
    ((False, (12, 0)), [(12, 20)]), ((False, (-30, 0)), None), ((False, (0, 20)), None), ((True, (0, 0)), None),
    ((False, (-2, 0), (0, 2)), [(0, 2), (18, 20)]), ((True, (2, 4), (4, 6)), [(2, 6)]), ((False, (0, 5), (3, 8)), [(0, 8)]),
    ((False, (4, 9), (25, 30)), [(4, 9)]), ((False, (25, 30)), None),               # past the end of the video
    ((False, (0, 2), (9, 9)), None), ((False, (0, 10), (10, 0)), None), ((False,), None),
    ('{"says": "keep", "from": 4, "to": 9}', None), ('{"says": "keep", "parts": [{"from": 9}]}', None),
    ('{"says": "keep", "parts": 4}', None), ('{"says": 4', None), ("hm", None), (None, None)])
def test_the_question_before_a_cut(answer, named):
    got = []
    if isinstance(answer, tuple):
        named = named and (answer[0], named)
        answer = json.dumps({"says": "keep" if answer[0] else "cut", "parts": [{"from": a, "to": b} for a, b in answer[1:]]})
    assert agent.cut_named("4 to 9", "Which part should go?", 20, lambda p, shape: got.append(p) or answer) == named
    asked = got[0][1]["content"]
    assert "Which part should go?" in asked and asked.endswith("4 to 9") and "20" not in asked and len(got) == 1


@pytest.mark.parametrize(("message", "asked_back", "timed", "looks"), [
    ("cut the outro", "", '{"time": "no"}', 1), ("cut the last five seconds", "", '{"time": "yes"}', 2),
    ("cut the last five seconds", "", "hm", 2), ("cut the last five seconds", "", None, 2),
    ("yes", "Should I cut the last 5 seconds?", None, 1), ("\u0627\u062d\u0630\u0641 \u0622\u062e\u0631 \u0665", "", None, 1)])
def test_a_message_without_a_time_names_no_part(message, asked_back, timed, looks):
    """"Cut the outro" was read as the last 5 seconds, the example's."""
    got = []

    def look(prompt, shape):
        got.append(prompt[0]["content"])
        return timed if "time" in shape["properties"] else '{"says": "cut", "parts": [{"from": -5, "to": 0}]}'

    assert agent.cut_named(message, asked_back, 20, look) == (None if "no" in str(timed) else (False, [(15, 20)]))
    assert len(got) == looks and (agent.CUT_SYSTEM in got) is ("no" not in str(timed))


# ---- an ask that names a time and wants no part to go ----------------------------------------------

LAST5_OUT = ("cut_out", {"from": 15, "to": 20})
AGREE = {"meant": lambda *a: (False, [(15, 20)]), "gone": lambda *a: True}         # both looks say: those 5 go


def test_a_cut_for_another_kind_of_ask_is_not_made(desk):
    """"Speed up the last 5 seconds" lost those 5: the two looks at the part
    only know "gone" and "left", and both agreed with the model's cut."""
    edits, screen = desk()
    asked_of = []
    out, asked = chat([say(LAST5_OUT, LAST5_OUT), say(text="How much faster should it be?")], edits.call, **AGREE,
                      message="speed up the last 5 seconds", kinds=lambda *a: asked_of.append(a) or ["speed"])
    assert screen.rev == 0 and out["reply"] == "How much faster should it be?" and not out["steps"]
    assert asked_of == [("speed up the last 5 seconds", "")] and str(asked[1]).count("they did not ask for a part to go") == 2
    # Sent again after that: the app says why, and what did change is told.
    out, _ = chat([say(LAST5_OUT), say(LAST5_OUT)], edits.call, message="speed up the last 5 seconds", kinds=lambda *a: ["speed"], **AGREE)
    assert screen.rev == 0 and out["reply"] == chat_tools.NO_PART
    out, _ = chat([say(LAST5_OUT, MUTE), say(LAST5_OUT)], edits.call, message="mute the last 5 seconds", kinds=lambda *a: ["sound"], **AGREE)
    assert out["reply"] == "The video's sound is now off." and pieces(screen) == [(0, 20)]


@pytest.mark.parametrize(("kind", "line"), [("split", agent.SPLIT_BY_HAND), ("shorter", chat_tools.WHICH_END)])
def test_a_split_or_a_length_is_answered_and_never_cut(desk, kind, line):
    """"Cut it at 10 seconds" lost all after 10, "make it 5 seconds shorter"
    the last 5 without asking which end."""
    edits, screen = desk()
    out, asked = chat([say(LAST5_OUT)], edits.call, kinds=lambda *a: [kind], **AGREE)
    assert out["reply"] == line and len(asked) == 1 and screen.rev == 0
    # Beside something else: that is done, and the line stands under it.
    out, _ = chat([say(LAST5_OUT, MUTE), say(text="Done.")], edits.call, kinds=lambda *a: ["sound", kind], **AGREE)
    assert out["reply"] == f"The video's sound is now off.\n{line}" and pieces(screen) == [(0, 20)]


@pytest.mark.parametrize("kinds", [lambda *a: ["remove"], lambda *a: ["speed", "remove"], lambda *a: None, lambda *a: 1 / 0])
def test_a_part_to_go_is_cut_beside_another_change_and_when_the_look_fails(desk, kinds):
    edits, screen = desk()
    assert chat([say(LAST5_OUT)], edits.call, kinds=kinds, **AGREE)[0]["reply"].startswith("Cut out 15-20 s.") and pieces(screen) == [(0, 15)]


def test_an_answer_to_a_question_is_read_with_it_and_one_to_the_line_gets_the_line(desk):
    edits, screen = desk()
    got = []
    history = [{"role": "user", "content": "make it 5 seconds shorter"}, {"role": "assistant", "content": chat_tools.WHICH_END}]
    out, _ = chat([say(LAST5_OUT)], edits.call, message="the end", history=history, kinds=lambda *a: got.append(a) or ["remove"], **AGREE)
    assert got == [("the end", chat_tools.WHICH_END)] and out["reply"].startswith("Cut out 15-20 s.")
    edits.close()
    edits, screen = desk()              # the same answer, sorted as no ask for a change
    out, asked = chat([say(LAST5_OUT)], edits.call, message="from the end", history=history, wants="other", **AGREE)
    assert out["reply"] == chat_tools.WHICH_END and len(asked) == 1 and screen.rev == 0
    edits.close()
    edits, screen = desk()
    out, _ = chat([say(LAST5_OUT)], edits.call, message="go on", history=ASKED_ABOUT, kinds=lambda *a: ["other"], **AGREE)
    assert out["reply"] == ASKED_ABOUT[1]["content"] and screen.rev == 0
    out, _ = chat([say(LAST5_OUT, MUTE)], edits.call, message="mute it instead", history=ASKED_ABOUT, kinds=lambda *a: ["sound"], **AGREE)
    assert out["reply"] == "The video's sound is now off." and pieces(screen) == [(0, 20)]


@pytest.mark.parametrize(("answer", "kinds"), [
    ('{"asks": ["speed", "remove"]}', ["speed", "remove"]), ('{"asks": ["split"]}', ["split"]), ('{"asks": ["cut"]}', None),
    ('{"asks": []}', None), ('{"asks": 4}', None), ('{"asks', None), ("hm", None), (None, None)])
def test_which_kinds_of_change_a_message_asks_for(answer, kinds):
    got = []
    assert agent.kinds_asked("the end", "Which part?", lambda p, shape: got.append(p) or answer) == kinds
    assert "Which part?" in got[0][1]["content"] and got[0][1]["content"].endswith("the end")


def test_a_stretch_that_was_refused_is_told_beside_one_that_was_cut(desk):
    for calls in ((40, 44), (5, 8)), ((5, 8), (40, 44)):
        edits, _ = desk()
        out, _ = chat([say(*(("cut_out", {"from": a, "to": b}) for a, b in calls))], edits.call)
        assert out["reply"] == ("Cut out 5-8 s.\nThe video is now 17 s long. It was 20 s.\nThe video ends at 20 s, so "
                                "nothing was cut from 40 s.")
        edits.close()


@pytest.mark.parametrize("wants", ["edit", "other", None])
@pytest.mark.parametrize("text", [
    "I can't split the video from here. In the editor, move the playhead to 10 seconds and press Ctrl+B.",
    "To split it at 10 seconds, move the playhead there and press **Ctrl + B**.", "You can split it yourself: Ctrl+B."])
def test_how_to_split_by_hand_is_said_by_the_app(desk, text, wants):
    edits, screen = desk()
    assert "Ctrl+B" in edits.facts
    out, asked = chat([say(text=text)], edits.call, message="split it at 10", wants=wants)
    assert out["reply"] == out["said"][0]["text"] == agent.SPLIT_BY_HAND and len(asked) == 1 and screen.rev == 0


def test_a_wrong_tool_name_is_not_told_once_the_right_one_worked():
    wrong = {"tool": "clips_speed", "arguments": {}, "result": "There is no tool called clips_speed."}
    right = {"tool": "clip_speed", "arguments": {}, "result": "The speed was changed."}
    assert agent.edits_refused([wrong, right]) == [] and agent.edits_refused([wrong]) == [wrong["result"]]


def test_asking_which_clip_gets_one_note_and_a_real_question_stands(desk):
    edits, screen = desk()
    out, asked = chat([say(text="Which clip? Please give the clip ID."), say(MUTE)], edits.call, message="mute it")
    assert asked[1][-1]["content"] == agent.WHICH_NUDGE and out["reply"] == "The video's sound is now off."
    out, _ = chat([say(text="Which clip, and what should I fix?"), say(text="Understood.")], Offered().lines, message="fix it")
    assert out["reply"] == "Which clip, and what should I fix?"
    out, asked = chat([say(text="Which clip?")], None, editing=None)
    assert len(asked) == 1


def test_a_refused_remove_is_not_told_to_be_tried_again(desk):
    edits, _ = desk()
    title = ("title_add", {"start": 12, "style": {"content": "WOW"}})
    out, asked = chat([say(title), say(CUT3), say(text="I couldn't cut the start.")], edits.call)
    assert len(asked) == 3 and out["reply"].startswith('Added the title "WOW" from 12 to 16 s.\nNothing was cut: ')


def test_what_is_not_known_ends_the_reply_in_the_apps_own_words(desk):
    edits, screen = desk()
    screen.next = ["", "timeout"]
    out, asked = chat([say(CUT3, MUTE)], edits.call)
    assert out["reply"] == f"Split at 3 s. Nothing was removed.\n{chat_tools.UNSURE}"
    assert len(asked) == 1 and len(out["steps"]) == 1


CLAIMS = ["I cut the first 3 seconds.", "I muted the video.", "Undone.", "Muted.", "Title added.", "It's back to normal.",
          "I have restored the original volume and audio.", "The clip is unmuted.", "Hecho, el vídeo está silenciado."]


@pytest.mark.parametrize("claim", CLAIMS)
@pytest.mark.parametrize("wants", ["edit", None])
def test_an_ask_for_an_edit_that_changed_nothing_says_so_whatever_the_words(claim, wants):
    for second in (claim, "I understand the rule now: I will only confirm a change if a tool ran.", ""):
        out, _ = chat([say(text=claim), say(text=second)], None, message="mute it", wants=wants)
        assert out["reply"] == agent.NOTHING_CHANGED_LINE
    why = "I can't change the captions from here."
    assert chat([say(text=why)], None, message="yellow captions", wants=wants)[0]["reply"] == (
        f"{agent.NOTHING_CHANGED_LINE}\n\n{why}")


@pytest.mark.parametrize("claim", ["I cut the first 3 seconds.", "I muted the video.", "The clip has been muted.",
                                   "The volume is now at half.", "I've sped it up."])
def test_the_new_words_are_claims_only_while_the_tools_are_offered(claim):
    assert agent.claims_change(claim, True)
    out, _ = chat([say(text=claim), say(text=claim)], None, message="hello", wants="other")
    assert out["reply"] == agent.NOTHING_CHANGED_LINE


@pytest.mark.parametrize("fine", ["I can cut the first 3 seconds if you like.", "Nothing was cut.", "Should I cut it?",
                                  "I haven't muted it.", "Once it is cut, save it.", "What should I cut?", "Yes, the clip is muted.",
                                  "The video is split into 3 pieces."])
def test_words_that_claim_nothing_stay(fine):
    assert not agent.claims_change(fine, True)
    assert chat([say(text=fine)], None, message="hello", wants="other")[0]["reply"] == fine


def test_part_refused_is_told_by_the_app_and_never_by_the_model(desk):
    """gemma4:e4b once answered the app's note about it ("I understand. If I
    make a partial change ...") instead of the person."""
    for said in ("I muted it and cut the start.", "I understand. If I make a partial change, I will explain it.", ""):
        edits, _ = desk()
        out, asked = chat([say(MUTE, WHOLE), say(WHOLE), say(text=said)], edits.call)
        assert out["reply"] == f"The video's sound is now off.\n{chat_tools.WHOLE}" and len(asked) == 3
        edits.close()


def test_an_edit_made_after_a_note_is_told_by_the_app(desk):
    edits, _ = desk()
    out, _ = chat([say(text="I added the title."), say(("title_add", {"start": 0, "style": {"content": "GO"}})),
                   say(text="Got it. I'll make sure my replies reflect the tools used.")], edits.call,
                  message="add a title that says GO")
    assert out["reply"] == 'Added the title "GO" from 0 to 4 s.'


# ---- which project ---------------------------------------------------------------------------------

def test_the_project_is_the_one_shown_and_only_from_the_editor_page():
    whole = f'{agent.EDITOR_PLACE}, editing the whole video abc ("Stream"); no single clip is open'
    assert agent.editor_project(PLACE, PID) == agent.editor_project(whole, PID) == PID
    assert agent.editor_project(f"{agent.EDITOR_PLACE}, editing a video file from this PC", PID) == PID
    assert agent.editor_project(PLACE, "f" * 32) is None and agent.editor_project(PLACE, None) is None
    assert agent.editor_project(PLACE.split(";")[0], PID) is None
    for place in ("the Clips page, with clip 12 of video abc open", "the Library page", "", f"x; editor project {PID}"):
        assert agent.editor_project(place, PID) is None


def test_another_clip_by_number_is_not_the_open_one():
    assert agent.names_another_clip(PLACE, "cut clip 14 after 20 seconds")
    assert agent.names_another_clip(PLACE, "cut clips 12 and 14")
    assert not agent.names_another_clip(PLACE, "cut clip 12 after 20 seconds")
    assert agent.names_another_clip(PLACE, "mute #14") and agent.names_another_clip(PLACE, "clip #14 is too loud")


@pytest.mark.parametrize("words", [
    "cut this clip 6 seconds in", "make the clip 2 times faster", "cut the clip 10 to 15 seconds", "cut the clip 10-15",
    "speed up the clip 50 percent", "speed up the clip 1.5 times", "add a title that says #1 VICTORY ROYALE",
    'add the title "#1"', "cut the clip 0:10 to 0:15"])
def test_times_speeds_and_titles_name_no_clip(words):
    assert not agent.names_another_clip(PLACE, words)


# ---- the route -------------------------------------------------------------------------------------

@pytest.fixture
def route(tmp_path, monkeypatch, desk):
    pytest.importorskip("yaml")
    pytest.importorskip("numpy")
    pytest.importorskip("yt_dlp")
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    import shutil

    from fastapi.testclient import TestClient
    from test_agent_box import FakeOllama

    from llm.signin import catalog as signin
    from main import BUNDLED_CONFIG, load_config
    from server.api import create_app

    root = Path(__file__).resolve().parent.parent
    settings = tmp_path / "settings.yaml"
    shutil.copy(root / "config" / "settings.yaml", settings)
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(tmp_path / "data")
    config["llm"]["ollama_host"] = "http://127.0.0.1:1"
    app = create_app(config, settings)
    monkeypatch.setitem(sys.modules, "requests", FakeOllama({"gemma4:e4b": True}))
    monkeypatch.setattr(signin, "all_for", lambda data_dir: [])
    monkeypatch.setattr("core.binaries.editor_exe", lambda: "editor")
    seen: dict = {}

    def fake_run(message, history, tools, call_tool, host, model, **kw):
        seen.update(kw, tools=tools)
        made = seen.get("turns")
        if made is None:
            return {"reply": "ok", "steps": [], "plan": None, "model": model}
        return chat(made, call_tool, message=message, editing=kw.get("editing"),
                    wants="undo" if message == "undo that" else "edit")[0]

    monkeypatch.setattr(agent, "run", fake_run)
    http = TestClient(app, base_url="http://127.0.0.1")

    def send(message, screen, context=PLACE, turns=None, run=""):
        seen.clear()
        seen["turns"] = turns
        app.state.live_bridge = Bridge(screen)
        r = http.post("/agent/chat", json={"message": message, "model": "ollama/gemma4:e4b", "context": context,
                                           "run": run})
        assert r.status_code == 200, r.text
        return r.json()

    send.seen, send.app = seen, app
    return send


def test_the_route_edits_the_open_project_and_says_how_often_to_undo(route):
    screen = Screen(document())
    out = route("cut the first 3 seconds", screen, turns=[say(CUT3), say(text="I cut it.")])
    assert pieces(screen) == [(0.0, 17.0)] and out["edit_line"] == {"steps": 2} and out["reply"] == WAS_CUT
    assert set(chat_tools.NAMES) <= {t["name"] for t in route.seen["tools"]}
    assert route.seen["editing"].names == E and "Its pieces are c1" in route.seen["facts"]
    out = route("undo that", screen, turns=[])
    assert pieces(screen) == [(0.0, 20.0)] and "edit_line" not in out and out["reply"] == chat_tools.SAID_UNDO


def test_everywhere_else_nothing_starts_and_the_prompt_is_as_it_was(route, monkeypatch):
    def never(*a, **kw):
        raise AssertionError("a process was started")

    monkeypatch.setattr(automation, "Session", never)
    from server.mcp import TOOLS

    for context, screen in (("the Clips page, with clip 12 of video abc open", Screen(document())), ("", None),
                            (PLACE, None), (f"{agent.EDITOR_PLACE}, on its list of projects; no clip is open", None)):
        out = route("cut the first 3 seconds", screen, context=context)
        assert "editing" not in route.seen and "edit_line" not in out
        assert route.seen["tools"] == agent.box_tools(TOOLS, False)
        assert route.seen["facts"] == ""
        assert route.seen.get("shut", False) is (context != PLACE)
    assert not {t["name"] for t in TOOLS} & set(chat_tools.NAMES)


def test_the_system_prompt_is_the_one_before_this_change():
    import hashlib

    # Changed on purpose? The editing tools' lines belong in chat_tools.py.
    assert hashlib.sha256(agent.SYSTEM.encode("utf-8")).hexdigest() == SYSTEM_SHA


SYSTEM_SHA = "a4c2b4d5b90b3e4174689149aaad6f5cca32ce481ef893ae7374798a50e83c29"


def test_another_clip_named_offers_nothing_and_says_which_is_open(route):
    screen = Screen(document())
    route("cut clip 14 after 20 seconds", screen)
    assert "editing" not in route.seen and "video open in the editor, clip 12." in route.seen["facts"]
    assert "shut" not in route.seen


def test_the_animation_line_goes_when_an_editing_tool_runs(route):
    lines = []

    def look(name, args):
        lines.append(dict(route.app.state.animation_runs.runs))

    turns = [say(("title_add", {"start": 0, "style": {"content": "LETS GO"}})), say(text="I added it.")]
    real = chat_tools.Edits.call
    try:
        chat_tools.Edits.call = lambda self, n, a: (look(n, a), real(self, n, a))[1]
        route("Add a title that says LETS GO", Screen(document()), turns=turns, run="ask-1")
    finally:
        chat_tools.Edits.call = real
    assert lines == [{}]


# ---- captions no piece holds --------------------------------------------------------------------------

def captioned():
    """three() with captions as the app builds them: each heard in the piece
    that plays it, the ones across a join (4.6 and 8.7 s) in none."""
    raw = three()
    main = [c for c in docs.view(raw)["timelines"][0]["clips"] if c["trackId"] == LANE["game"]]
    for n, (start, length) in enumerate(((0.5, 1), (1.5, 1.5), (3.2, 1.4), (4.6, 0.9), (5.5, 1.5), (7, 1.7), (8.7, 0.8),
                                         (9.5, 1.5), (11, 2), (13, 1), (16, 2)), 20):
        item = words("caps", start, length, f"w{n}", kittyLookLink="captions")
        heard = docs.hear({"start": start, "duration": length}, main)
        raw["items"][f"c{n}"] = {**item, "heard": heard} if heard else item
    assert [i for i, v in raw["items"].items() if v.get("kittyLookLink") and "heard" not in v] == ["c23", "c26"]
    return raw


def seen(view, at):
    """What shows at a moment: the picture's place in the file, by lane, and
    the caption."""
    out = {}
    for c in view["timelines"][0]["clips"]:
        if c["start"] <= at < c["start"] + c["duration"]:
            out["words" if c["kind"] == "text" else c["trackId"]] = (
                c["text"]["content"] if c["kind"] == "text" else c["sourceStart"] + (at - c["start"]) * c["speed"])
    return out


def in_step(before, after, moments):
    """`moments`: (a time before, the same moment after)."""
    for was, now in moments:
        a, b = seen(before, was), seen(after, now)
        assert set(a) == set(b) and a.get("words") == b.get("words"), (was, now, a, b)
        assert all(abs(a[k] - b[k]) < 0.05 for k in a if k != "words"), (was, now, a, b)


def every(start, end, step=0.1):
    return [start + 0.05 + n * step for n in range(int((end - start) / step))]


CAPTION_CUTS = [(2, 4), (0, 3), (5, 9), (4.8, 5.2), (4.9, 8), (3, 4.9), (8.8, 9.4), (15, 21), (1, 1.2), (4, 10)]


def test_a_project_whose_captions_are_all_held_gets_the_plain_commands():
    from kitty_editor import chat_captions

    raw = captioned()
    every_clip = chat_captions.exact(docs.view(raw)["timelines"][0]["clips"], raw)
    clips = [c for c in every_clip if c.get(docs.HEARD) or c["kind"] != "text"]
    cut, speed = {"op": "removeClips", "clipIds": ["c2"], "ripple": True}, {"op": "setClipSpeed", "clipId": "c2", "speed": 2}
    assert chat_captions.removed(cut, clips) is cut and chat_captions.sped(speed, clips, False) is speed
    assert chat_captions.removed(cut, every_clip)["op"] == chat_captions.sped(speed, every_clip, True)["op"] == "batch"


def test_a_caption_across_a_join_keeps_clear_of_its_neighbours_at_a_new_speed():
    from kitty_editor import chat_captions

    raw = captioned()
    clips = chat_captions.exact(docs.view(raw)["timelines"][0]["clips"], raw)
    sent = chat_captions.sped({"op": "setClipSpeed", "clipId": "c2", "speed": 1.3}, clips, True)["commands"]
    starts = {m["clipId"]: m["start"] for c in sent if c["op"] == "moveClips" for m in c["moves"]}
    longer = {i: sum(c["delta"] for c in sent if c["op"] == "trimClip" and c["clipId"] == i) for i in starts}
    spans = sorted((starts[c["id"]], starts[c["id"]] + c["duration"] + longer[c["id"]], c["id"]) for c in clips
                   if c["kind"] == "text" and c["id"] in starts)
    tick = 1 / chat_captions.SECOND
    for (_, end, one), (start, _, two) in zip(spans, spans[1:]):
        if {one, two} & {"c23", "c26"}:             # two ticks or more, so that one is never enough to overlap
            assert 2 * tick < start - end < 0.001, (one, two)


def test_a_caption_on_a_piece_of_changing_speed_holds_a_new_speed_back(desk, monkeypatch):
    edits, screen = desk(captioned())
    monkeypatch.setattr(chat_tools.chat_captions, "bent", lambda clips, piece: True)
    assert edits.call("clip_speed", {"clipId": "c2", "speed": 2})[1]["said"].endswith(chat_tools.BENT) and screen.rev == 0


# ---- the real editor --------------------------------------------------------------------------------

def _real_editor():
    from core import binaries

    named = os.environ.get("CLIPS_KITTY_EDITOR_BUNDLE")
    exe = str(Path(named) / "clips-kitty-editor.exe") if named else binaries.editor_exe()
    return exe if exe and Path(exe).is_file() and automation.version_of(exe) else None


class Headless:
    """The window's stand-in here: the real editor with no window, holding
    the project; its own commands and undo, a revision counted here."""

    def __init__(self, session, path):
        self.session, self.path, self.rev = session, path, 0

    def status(self):
        return {"shown": {"project_id": PID}, "seen": True, "live": True}

    def shown(self, project_id):
        return True

    def read(self, project_id, path, **kw):
        raw = self.session.tool("project_get", path=self.path)["project"]
        return live.Snapshot(document=docs.view(raw), raw=raw, rev=self.rev)

    def apply(self, project_id, path, command, *, rev, timeout=15.0):
        assert rev == self.rev
        made = self.session.tool("edit_apply", path=self.path, command=command).get("createdId")
        self.rev += 1
        return live.Applied(rev_before=rev, rev_after=self.rev, created_id=made)

    def undo(self, project_id, path, *, rev, timeout=15.0):
        assert rev == self.rev
        self.session.tool("edit_undo", path=self.path)
        self.rev += 1
        return live.Applied(rev_before=rev, rev_after=self.rev)


MANIFEST = {"concat": "0.2.14", "name": "Clip", "video": {"width": 1080, "height": 1920, "rateNum": 60, "rateDen": 1}}


@contextmanager
def _real_window(tmp_path, monkeypatch, raw):
    """(the window, start()) on the real editor without a window, holding
    `raw`; start() gives one message's edits."""
    exe = _real_editor()
    if exe is None:
        pytest.skip("Clips Kitty Editor is not installed here")
    for name in ("APPDATA", "LOCALAPPDATA"):
        (tmp_path / name).mkdir()
        monkeypatch.setenv(name, str(tmp_path / name))
    home = tmp_path / "Clip"
    home.mkdir()
    (home / "project.concat").write_text(docs.dump(raw), encoding="utf-8")
    (home / "concat.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    monkeypatch.setattr(registry, "load", lambda data_dir, project_id: {"kind": "clip", "project_dir": str(home)})
    desk = chat_tools.Desk()
    with automation.Session(exe, [tmp_path], tmp_path / "window.log") as session:
        session.tool("project_open", path=str(home))
        window = Headless(session, str(home))

        def start():
            edits, note = desk.open(window, tmp_path, PID, exe, tmp_path / "chat.log")
            assert edits is not None, note
            return edits

        try:
            yield window, start
        finally:
            session.tool("project_close", path=str(home), save=False)


def test_with_the_real_editor(tmp_path, monkeypatch):
    with _real_window(tmp_path, monkeypatch, document()) as (window, start):
        begin = window.read(PID, "").raw
        t0 = time.monotonic()
        edits = start()
        assert time.monotonic() - t0 < 10 and [t["name"] for t in edits.tools] == list(chat_tools.NAMES)
        assert "path" not in {p for t in edits.tools for p in t["inputSchema"]["properties"]}
        assert '"id":"c1"' in edits.facts and "secret folder" not in edits.facts and '"id":"c2"' not in edits.facts
        for name, args in (CUT3, ("title_add", {"start": 0, "style": {"content": "LETS GO"}})):
            text, extra = edits.call(name, args)
            assert extra == {"said": chat_tools.SAID_BY[name]}, text
            assert "secret folder" not in text
        only = ids(type("S", (), {"doc": window.read(PID, "").document}))
        text, _ = edits.call("clip_update", {"clipId": only[0], "patch": {"volume": 0.5, "muted": True}})
        text, _ = edits.call("clip_speed", {"clipId": only[0], "speed": 2, "ripple": True})
        assert "That was refused: There is no piece 12." in edits.call("clip_speed", {"clipId": "12", "speed": 2})[0]
        assert edits.call("clip_speed", {"speed": 2})[0].startswith("That was refused: ")
        view = window.read(PID, "").document
        lanes = {c["trackId"]: c for c in view["timelines"][0]["clips"] if c["kind"] == "video"}
        assert {round(c["duration"], 2) for c in lanes.values()} == {8.5} and len(lanes) == 2
        assert lanes["t2"]["volume"] == 0.5 and lanes["t2"]["muted"] is True
        assert edits.steps() == 5
        edits.close()
        assert edits._session.ended()
        edits = start()
        assert edits.call("edit_undo", {})[1] == {"said": chat_tools.SAID_UNDO}
        edits.close()
        # Back as it was, so the hash that guards undo holds with the real editor.
        assert chat_tools.mark(window.read(PID, "").raw) == chat_tools.mark(begin)


@pytest.mark.parametrize("sent", [{}, {"ripple": False}])
def test_the_real_editor_leaves_no_gap_between_three_pieces(tmp_path, monkeypatch, sent):
    with _real_window(tmp_path, monkeypatch, three()) as (window, start):
        edits = start()

        def lane(name):
            view = window.read(PID, "").document
            return [(round(c["start"], 2), round(c["duration"], 2)) for c in sorted(
                view["timelines"][0]["clips"], key=lambda c: c["start"]) if c["trackId"] == LANE[name]]

        for one in [c["id"] for c in chat_tools.main_pieces(window.read(PID, "").document)]:
            edits.call("clip_speed", {"clipId": one, "speed": 2, **sent})
        assert lane("game") == lane("cam") == [(0.0, 2.5), (2.5, 2.0), (4.5, 6.0)]
        edits.close()
        edits = start()
        edits.call("cut_out", {"from": 2.5, "to": 4.5})
        assert lane("game") == lane("cam") == [(0.0, 2.5), (2.5, 6.0)]
        # A title at the end stays inside.
        edits.call("title_add", {"start": 8.5, "style": {"content": "BYE"}})
        view = window.read(PID, "").document
        assert max(c["start"] + c["duration"] for c in view["timelines"][0]["clips"]) == pytest.approx(8.5, abs=0.02)
        assert any(c["kind"] == "text" and c["start"] == pytest.approx(4.5, abs=0.02)
                   for c in view["timelines"][0]["clips"])
        edits.close()


def _by_hand(window, *commands):
    for command in commands:
        window.apply(PID, "", command, rev=window.rev)


def _hand_cut(window, a, b):
    """The same cut with the editor's own commands, one by one."""
    def main():
        return chat_tools.main_pieces(window.read(PID, "").document)

    for at in (a, b):
        over = [c["id"] for c in main() if c["start"] + 0.001 < at < c["start"] + c["duration"] - 0.001]
        if over:
            _by_hand(window, {"op": "splitClips", "clipIds": over, "time": at})
    _by_hand(window, {"op": "removeClips", "ripple": True, "clipIds": [
        c["id"] for c in main() if c["start"] >= a - 0.001 and c["start"] + c["duration"] <= b + 0.001]})


def _plain(view):
    """Every clip with all its settings, ids and links by their order."""
    names, out = {}, []
    for c in sorted(view["timelines"][0]["clips"], key=lambda c: (c["trackId"], c["start"])):
        c = {k: round(v, 5) if isinstance(v, float) else v for k, v in c.items() if k not in ("id", docs.SOURCE)}
        if c.get(docs.HEARD):
            c[docs.HEARD] = {k: v for k, v in c[docs.HEARD].items() if k != "clip"}
        if c.get("kittyTimeLink"):
            c["kittyTimeLink"] = names.setdefault(c["kittyTimeLink"], len(names))
        out.append(c)
    return out


def test_the_real_editor_cuts_as_by_hand(tmp_path, monkeypatch):
    raw = captioned()
    for one in ("c23", "c26"):                      # every caption held: nothing of ours is added
        raw["items"].pop(one)
    with _real_window(tmp_path, monkeypatch, raw) as (window, start):
        begin = chat_tools.mark(window.read(PID, "").raw)
        for a, b in [*CAPTION_CUTS, (0, 5), (3, 11)]:
            _hand_cut(window, a, b)
            hand = _plain(window.read(PID, "").document)
            while chat_tools.mark(window.read(PID, "").raw) != begin:
                window.undo(PID, "", rev=window.rev)
            edits = start()
            assert edits.call("cut_out", {"from": a, "to": b})[1] == {"said": "The stretch was cut out."}, (a, b)
            assert _plain(window.read(PID, "").document) == hand, (a, b)
            edits.call("edit_undo", {})
            edits.close()
            assert chat_tools.mark(window.read(PID, "").raw) == begin, (a, b)


def test_the_real_editor_keeps_captions_across_a_join_in_step_with_a_cut(tmp_path, monkeypatch):
    with _real_window(tmp_path, monkeypatch, captioned()) as (window, start):
        before = window.read(PID, "").document
        begin = chat_tools.mark(window.read(PID, "").raw)
        for a, b in CAPTION_CUTS:
            edits = start()
            assert edits.call("cut_out", {"from": a, "to": b})[1] == {"said": "The stretch was cut out."}, (a, b)
            after = window.read(PID, "").document
            # A caption more than half cut away may go; nothing else changes.
            half = [c for c in before["timelines"][0]["clips"] if c["kind"] == "text"
                    and a <= c["start"] + c["duration"] / 2 <= b]
            in_step(before, after, [(t, t if t < a else t - (b - a)) for t in every(0, 21)
                                    if not a - 0.03 < t < b + 0.03
                                    and not any(c["start"] - 0.03 < t < c["start"] + c["duration"] + 0.03 for c in half)])
            assert {c["trackId"] for c in after["timelines"][0]["clips"] if c["kind"] == "text"} == {LANE["caps"]}
            edits.call("edit_undo", {})
            edits.close()
            assert chat_tools.mark(window.read(PID, "").raw) == begin, (a, b)


@pytest.mark.parametrize("bottom", [True, False])           # the bottom lane takes the others along
@pytest.mark.parametrize("speed", [2, 1.5, 0.7, 0.5])
def test_the_real_editor_keeps_captions_across_a_join_in_step_with_a_speed(tmp_path, monkeypatch, speed, bottom):
    raw = captioned()
    if not bottom:
        raw["lanes"]["t1"] = {"sequence": "tl1", "order": "a"}
    with _real_window(tmp_path, monkeypatch, raw) as (window, start):
        before = window.read(PID, "").document
        begin = chat_tools.mark(window.read(PID, "").raw)

        def pictures():
            return [c for c in _plain(window.read(PID, "").document) if c["kind"] != "text"]

        for one in ("c2", "c4", "c6"):
            _by_hand(window, {"op": "setClipSpeed", "clipId": one, "speed": speed, "ripple": True})
        hand = pictures()
        for _ in range(3):
            window.undo(PID, "", rev=window.rev)
        edits = start()
        for one in ("c2", "c4", "c6"):
            assert edits.call("clip_speed", {"clipId": one, "speed": speed})[1] == {"said": "The speed was changed."}
        assert edits.steps() == 3 and pictures() == hand
        after = window.read(PID, "").document
        in_step(before, after, [(t, t / speed) for t in every(0, 21) if all(
            abs(t - x) > 0.04 for c in before["timelines"][0]["clips"] for x in (c["start"], c["start"] + c["duration"]))])
        texts = [c for c in after["timelines"][0]["clips"] if c["kind"] == "text"]
        assert len(texts) == 11 and {c["trackId"] for c in texts} == {LANE["caps"]}
        assert sum(1 for c in texts if c.get(docs.HEARD)) == 9          # held as before
        edits.call("cut_out", {"from": 2, "to": 4})                      # and a cut after it
        assert edits.lines()[0]["values"] == {"what": "2-4"}
        edits.call("edit_undo", {})
        edits.close()
        assert chat_tools.mark(window.read(PID, "").raw) == begin


@pytest.mark.parametrize("speeds", [(1.1,), (1.3,), (0.9,), (1.1, 1.5), (1.3, 0.9, 1.0)])
def test_the_real_editor_loses_no_caption_at_an_uneven_speed(tmp_path, monkeypatch, speeds):
    with _real_window(tmp_path, monkeypatch, captioned()) as (window, start):
        def captions():
            return {c["id"]: c for c in window.read(PID, "").document["timelines"][0]["clips"] if c["kind"] == "text"}

        before = captions()
        edits = start()
        for speed in speeds:
            for one in [c["id"] for c in chat_tools.main_pieces(window.read(PID, "").document)]:
                edits.call("clip_speed", {"clipId": one, "speed": speed})
        edits.close()
        after = captions()
        assert set(after) == set(before) and {c["trackId"] for c in after.values()} == {LANE["caps"]}
        for one, c in after.items():
            for key in ("start", "duration"):
                assert c[key] == pytest.approx(before[one][key] / speeds[-1], abs=0.001), one


def test_the_editor_process_is_told_where_a_moved_librarys_files_are(tmp_path, monkeypatch):
    """The editor's models, voices and sounds move along with the data
    folder. Its process gets that folder, and no other CLIPS_KITTY_ name."""
    from types import SimpleNamespace

    from core import paths

    relay = SimpleNamespace(address="127.0.0.1:1", token="t")
    moved = tmp_path / "moved"
    monkeypatch.setenv(paths.EDITOR_DATA_ENV, "left over")
    monkeypatch.setattr(paths, "ACTIVE_DATA_DIR", str(moved))
    assert not [k for k in chat_tools.child_env(relay) if k.upper().startswith("CLIPS_KITTY_")]
    (moved / "editor-data").mkdir(parents=True)
    env = chat_tools.child_env(relay)
    assert {k: v for k, v in env.items() if k.upper().startswith("CLIPS_KITTY_")} == {paths.EDITOR_DATA_ENV: str(moved / "editor-data")}
