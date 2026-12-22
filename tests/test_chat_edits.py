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
        elif op == "removeClips":
            for i in group:
                gone = items.pop(i)
                for v in items.values():
                    if command.get("ripple") and v["lane"] == gone["lane"] and v["start"] > gone["start"]:
                        v["start"] -= gone["len"]
        elif op == "setClipSpeed":
            for i in group:
                was = items[i]["len"]
                items[i]["len"] = round(was / command["speed"])
                for v in items.values():
                    if command.get("ripple") and v["lane"] == items[i]["lane"] and v["start"] > items[i]["start"]:
                        v["start"] += items[i]["len"] - was
                items[i]["content"]["media"]["time"]["linear"]["speed"] = docs.ratio(command["speed"])
        elif op == "updateClip":
            sound = items[command["clipId"]].setdefault("sound", {})
            sound.update({k: v for k, v in command["patch"].items() if k in ("volume", "muted")})
        self.undos.append(before)
        self.rev += 1
        if how == "late":
            raise live.Refused("timeout")
        return made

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
    assert edits.names == {"clip_update", "clip_speed", "title_add", "edit_undo"}
    assert "To cut or delete" not in edits.facts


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


@pytest.mark.parametrize(("item", "what"), [
    (words("top", 12, 3), "a title or text"), (words("top", 0, 20), "a title or text"),
    (picture("top", 4, 3, kittyAnimation={"file": "x"}), "an animation"),
    (picture("top", 4, 3, kittyVoice={"id": "v"}), "a voice-over")])
def test_what_a_cut_would_leave_behind_is_named_and_nothing_is_cut(desk, item, what):
    """Told by the app: gemma4:e4b left out what was in the way."""
    edits, screen = desk(document(c9=item))
    said = (f"The cut or speed change wasn't made: the video has {what} that would no longer fit the picture, but you "
            "can do it by hand in the editor.")
    for call in (SPLIT3, ("clip_speed", {"clipId": "c1", "speed": 2}), CUT):
        out, _ = chat([say(call), say(text="You can do that by hand.")], edits.call)
        assert out["reply"] == said
    assert screen.rev == 0


def test_a_title_at_the_start_does_not_hold_cutting_back(desk):
    assert "clips_split" in desk(document(c9=words("top", 0, 3)))[0].names


def test_a_project_with_no_picture_offers_no_cutting_and_never_fails(desk):
    raw = document()
    raw["items"] = {"c9": words("top", 0, 3)}
    assert desk(raw)[0].names == {"clip_update", "title_add", "edit_undo"}
    assert chat_tools.loose(docs.view(raw)) == [] and chat_tools.main_pieces(docs.view(raw)) == []


def test_a_very_long_timeline_is_not_given_whole(desk):
    raw = document()
    raw["items"] = {f"c{n}": picture("game", n, 1, f"k{n}") for n in range(60)}
    edits, _ = desk(raw)
    assert edits.names == {"title_add", "edit_undo"} and len(edits.facts) < 1500
    assert "too many pieces" in edits.facts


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


# ---- the edits -----------------------------------------------------------------------------------

def test_a_cut_keeps_the_linked_pieces_together_and_the_models_path_is_ignored(desk):
    edits, screen = desk()
    text, extra = edits.call("clips_split", {"clipIds": ["c1"], "time": 3, "path": "D:/elsewhere"})
    assert '"createdId"' in text and extra == {"said": "The video was split."}
    edits.call("clips_remove", {"clipIds": ["c1"], "ripple": True})
    assert pieces(screen) == pieces(screen, "cam") == [(0.0, 17.0)]
    assert edits.steps() == 2


def test_a_title_goes_above_and_a_removed_title_leaves_the_others_in_place(desk):
    edits, screen = desk(document(c8=words("top", 0, 1), c9=words("top", 2, 1)))
    edits.call("title_add", {"start": 0, "style": {"content": "LETS GO"}})
    assert screen.got[-1]["above"] is True
    edits.call("clips_remove", {"clipIds": ["c8"], "ripple": True})
    assert "That was refused" not in str(edits.window.why) and screen.got[-1]["ripple"] is False


@pytest.mark.parametrize(("name", "args", "said"), [
    ("clip_update", {"clipId": "12", "patch": {"muted": True}}, "There is no piece 12. The video's pieces are c1."),
    ("clips_split", {"clipIds": ["c1"], "time": 25}, "25 s is not inside c1 (0 to 20 s)."),
    ("clips_remove", {"clipIds": ["c1"]}, "That would delete the whole video."),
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
    assert said in edits.call("clips_split", {"clipIds": ["c1"], "time": 3})[0]


def test_a_change_by_hand_meanwhile_is_a_refusal_and_never_tried_again(desk):
    edits, screen = desk()
    screen.by_hand()
    rev = screen.rev
    for _ in range(2):
        assert chat_tools.CHANGED in edits.call("clips_split", {"clipIds": ["c1"], "time": 3})[0]
    assert screen.rev == rev and edits.steps() == 0


def test_a_change_by_hand_between_two_edits_of_a_reply_stops_the_second(desk):
    edits, screen = desk()
    edits.call("clips_split", {"clipIds": ["c1"], "time": 3})
    screen.by_hand()
    assert chat_tools.CHANGED in edits.call("clips_remove", {"clipIds": ["c1"], "ripple": True})[0]
    assert len(pieces(screen)) == 2 and edits.steps() == 0     # Ctrl+Z would take back the person's own first


def test_a_title_added_in_the_same_reply_stops_the_cut_after_it(desk):
    edits, screen = desk()
    edits.call("title_add", {"start": 12, "style": {"content": "WOW"}})
    for name, args in (("clips_split", {"clipIds": ["c1"], "time": 3}), ("clip_speed", {"clipId": "c1", "speed": 2}),
                       ("clips_remove", {"clipIds": ["c1"]})):
        assert "a title or text that would no longer fit the picture, but you can do it by hand" in edits.call(name, args)[0]
    assert pieces(screen) == [(0.0, 20.0)]


def test_a_title_that_would_outlast_the_video_stops_the_cut(desk):
    edits, screen = desk(document(c9=words("top", 0, 12)))
    assert "last longer than the video" in edits.call("clip_speed", {"clipId": "c1", "speed": 2})[0]
    edits.call("clips_split", {"clipIds": ["c1"], "time": 10})
    assert "last longer than the video" in edits.call("clips_remove", {"clipIds": [ids(screen)[1]]})[0]
    assert "That was refused" not in edits.call("clip_speed", {"clipId": "c1", "speed": 1.25})[0]


def test_an_animation_from_the_same_reply_is_a_step_and_stops_a_cut(desk):
    edits, screen = desk()
    screen.raw["items"]["c50"] = picture("top", 2, 3, kittyAnimation={"file": "x"})
    screen.undos.append(document())
    screen.rev += 1
    edits.window.own_tool_ran(True)
    assert edits.steps() == 1
    assert "an animation" in edits.call("clips_split", {"clipIds": ["c1"], "time": 3})[0]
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
    edits.call("clips_remove", {"clipIds": [ids(screen)[1]], **sent})
    assert pieces(screen) == pieces(screen, "cam") == [(0.0, 2.5), (2.5, 6.0)]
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
    assert ("doesn't get longer" in extra["said"]) is moved and text.startswith(extra["said"] if moved else "{")


def test_a_title_past_the_end_is_refused(desk):
    edits, screen = desk()
    said = "That was refused: The video ends at 20 s, so a title can't start at 40 s."
    assert edits.call("title_add", {"start": 40, "style": {"content": "BYE"}}) == (said, {"said": said})
    assert screen.rev == 0


def test_a_title_without_words_is_refused_and_the_next_try_counts(desk):
    edits, screen = desk()
    good = ("title_add", {"start": 0, "style": {"content": "LETS GO"}})
    out, _ = chat([say(("title_add", {"start": 0})), say(good), say(text="I added the title.")], edits.call)
    assert out["reply"] == "I added the title." and screen.rev == 1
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
    for name, args in (("clips_split", {"clipIds": ["c1"], "time": 3}), ("clip_speed", {"clipId": "c1", "speed": 2}),
                       ("title_add", {"start": 0, "style": {"content": "GO"}}),
                       ("clip_update", {"clipId": "c1", "patch": {"volume": 0.5}})):
        edits, screen = desk()
        screen.next = ["late"]
        text, extra = edits.call(name, args)
        assert extra == {"said": chat_tools.SAID_BY.get(name, chat_tools.SAID)} and edits.steps() == 1, (name, text)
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
    text, extra = edits.call("clips_split", {"clipIds": ["c1"], "time": 3})
    assert text == chat_tools.UNSURE and extra == {"said": chat_tools.UNSURE, "stop": True}
    desk.bridge.apply = real
    assert edits.call("clips_split", {"clipIds": ["c1"], "time": 3})[1]["stop"] is True
    assert len(pieces(screen)) == 1 and edits.steps() == 0


def test_a_server_that_ends_in_the_middle_is_not_known_either(desk, monkeypatch):
    monkeypatch.setenv("FAKE_MCP_DIE", "clips_split")
    edits, _ = desk()
    assert edits.call("clips_split", {"clipIds": ["c1"], "time": 3})[1] == {"said": chat_tools.UNSURE, "stop": True}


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

def _speed_twice(desk, screen=None):
    edits, screen = desk(screen)
    edits.call("clips_split", {"clipIds": ["c1"], "time": 10})
    for one in ids(screen):
        edits.call("clip_speed", {"clipId": one, "speed": 2})
    assert edits.steps() == 3
    edits.close()
    return screen


def test_undo_takes_back_every_step_of_the_last_changing_reply(desk):
    start = document()
    screen = _speed_twice(desk)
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
    screen = _speed_twice(desk)
    edits, _ = desk(screen)
    edits.call("title_add", {"start": 0, "style": {"content": "GO"}})
    edits.call("edit_undo", {})
    assert edits.steps() == 0 and len(screen.undos) == 3


def test_undo_is_refused_after_a_change_by_hand_and_after_a_restart(desk):
    screen = _speed_twice(desk)
    screen.by_hand()
    assert chat_tools.HAND_UNDO in desk(screen)[0].call("edit_undo", {})[0]


def test_an_old_revision_number_of_a_new_editor_never_matches(desk):
    screen = _speed_twice(desk)
    again = Screen(copy.deepcopy(screen.raw))       # the editor started again: 0
    for _ in range(3):
        again.by_hand()
    assert again.rev == screen.rev
    edits, _ = desk(again)
    assert chat_tools.HAND_UNDO in edits.call("edit_undo", {})[0] and again.rev == 3


def test_undo_that_stops_part_way_says_how_far_it_got(desk):
    screen = _speed_twice(desk)
    edits, _ = desk(screen)
    screen.next = ["", "sheet"]
    text, extra = edits.call("edit_undo", {})
    assert text.startswith("1 of 3 steps were taken back. Close the Save window") and extra["stop"] is True


def test_an_undo_with_no_answer_counts_only_when_the_project_shows_it(desk):
    screen = _speed_twice(desk)
    edits, _ = desk(screen)
    screen.next = ["late"]
    assert edits.call("edit_undo", {})[1] == {"said": chat_tools.SAID_UNDO}
    edits.close()
    screen = _speed_twice(desk)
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
    assert chat_tools.GONE in edits.call("clips_split", {"clipIds": ["c1"], "time": 3})[0]


def test_the_process_ends_when_the_engine_goes_away(desk, monkeypatch, tmp_path):
    edits, _ = desk()
    edits._session._proc.stdin.close()              # what an ended engine leaves
    edits._session._proc.wait(timeout=10)
    assert edits._session.ended()


# ---- the reply (server/agent.py) -------------------------------------------------------------------

E = frozenset(chat_tools.NAMES)


def say(*calls, text=""):
    calls = [(n, a, None) for n, a in calls]
    return {"message": {"role": "assistant", "content": text}, "calls": calls, "text": text,
            "tool_message": lambda name, call_id, out: {"role": "tool", "content": out}}


def chat(turns, call_tool, message="cut the first 3 seconds", editing=E, judge=None):
    asked, turns = [], list(turns)

    def ask(messages):
        asked.append(copy.deepcopy(messages))
        turn = turns.pop(0)
        if isinstance(turn, Exception):
            raise turn
        return turn

    out = agent._exchange([{"role": "user", "content": message}], [], call_tool, ask, "m", editing=editing,
                          judge=judge)
    return out, asked


SPLIT3 = ("clips_split", {"clipIds": ["c1"], "time": 3})
CUT = ("clips_remove", {"clipIds": ["c1"], "ripple": True})


def test_a_refused_remove_runs_again_after_the_split(desk):
    edits, screen = desk()
    out, _ = chat([say(CUT), say(SPLIT3), say(CUT), say(text="I cut the first 3 seconds.")], edits.call)
    assert pieces(screen) == [(0.0, 17.0)] and out["reply"] == "I cut the first 3 seconds."


def test_the_same_refused_call_with_no_change_between_is_not_run_again(desk):
    edits, _ = desk()
    out, _ = chat([say(CUT), say(CUT), say(text="I can't: that would delete the whole video.")], edits.call)
    assert out["steps"][1]["result"].startswith(agent.SAME_REFUSED)


def test_the_tools_own_data_is_never_the_reply(desk):
    edits, _ = desk()
    out, asked = chat([say(("title_add", {"start": 0, "style": {"content": "GO"}})), say()], edits.call)
    assert out["reply"] == "The title was added." and "{" not in json.dumps([s["result"] for s in out["steps"]])
    assert '"timeline"' in asked[1][-1]["content"]              # the model still gets it
    edits.close()
    edits, _ = desk()
    volume = [say(("clip_update", {"clipId": "c1", "patch": {"volume": n / 10}})) for n in range(agent.MAX_TURNS)]
    out, _ = chat(volume, edits.call)
    assert out["reply"].startswith(chat_tools.SAID + "\n\nI stopped there")


class Http(Exception):
    def __init__(self, status):
        self.response = type("R", (), {"status_code": status})()


def test_a_model_that_fails_is_asked_once_more_and_what_was_done_is_told(desk):
    edits, _ = desk()
    out, _ = chat([say(SPLIT3), Http(500), say(CUT), say(text="I cut it.")], edits.call)
    assert out["reply"] == "I cut it." and len(out["steps"]) == 2
    edits.close()
    edits, _ = desk()
    out, _ = chat([say(SPLIT3), say(CUT), Http(500), Http(500)], edits.call)
    assert out["reply"] == f"The piece was removed.\n\n{agent.STOPPED_AFTER}" and edits.steps() == 2
    with pytest.raises(Http):
        chat([Http(500), Http(500)], edits.call)        # nothing changed: as before
    with pytest.raises(Http):
        chat([Http(500)], edits.call, editing=frozenset())


def test_a_reply_that_only_split_is_asked_once_and_never_says_a_cut(desk):
    edits, _ = desk()
    title = ("title_add", {"start": 0, "style": {"content": "GO"}})
    out, asked = chat([say(SPLIT3, title), say(text="I added the title and removed the first 3 seconds."), say(CUT),
                       say(text="Done, it is cut.")], edits.call)
    assert asked[2][-1]["content"] == agent.SPLIT_NUDGE and out["reply"] == "The title was added. The piece was removed."
    edits.close()
    edits, _ = desk()
    out, _ = chat([say(SPLIT3), say(text="The first 3 seconds have been removed."), say(text="Understood.")],
                  edits.call)
    assert out["reply"] == agent.SPLIT_ONLY
    edits.close()
    edits, _ = desk()
    out, _ = chat([say(SPLIT3), say(text="The video is split at 3 seconds."),
                   say(text="Got it. I will only say it is split.")], edits.call, message="split it at 3 seconds")
    assert out["reply"] == "The video is split at 3 seconds."


def test_asking_which_clip_gets_one_note_and_a_real_question_stands(desk):
    edits, screen = desk()
    out, asked = chat([say(text="Which clip? Please give the clip ID."),
                       say(("clip_update", {"clipId": "c1", "patch": {"muted": True}})), say(text="It is muted.")],
                      edits.call, message="mute it")
    assert asked[1][-1]["content"] == agent.WHICH_NUDGE and out["reply"] == chat_tools.SAID and screen.rev == 1
    out, _ = chat([say(text="Which clip, and what should I fix?"), say(text="Understood.")], edits.call, message="fix it")
    assert out["reply"] == "Which clip, and what should I fix?"
    out, asked = chat([say(text="Which clip?")], None, editing=frozenset())
    assert len(asked) == 1


def test_a_refused_remove_is_not_told_to_be_tried_again(desk):
    edits, _ = desk()
    title = ("title_add", {"start": 12, "style": {"content": "WOW"}})
    out, asked = chat([say(SPLIT3), say(title), say(CUT), say(text="The title is there, but I couldn't cut the start.")],
                      edits.call)
    assert len(asked) == 4 and out["reply"].startswith("The video was split. The title was added.\n\nThe cut or speed")


def test_what_is_not_known_ends_the_reply_in_the_apps_own_words(desk):
    edits, screen = desk()
    screen.next = ["", "timeout"]
    out, asked = chat([say(SPLIT3), say(CUT, SPLIT3)], edits.call)
    assert out["reply"] == f"The video was split.\n\n{chat_tools.UNSURE}" and len(asked) == 2 and len(out["steps"]) == 2


@pytest.mark.parametrize("claim", ["I cut the first 3 seconds.", "I muted the video.", "I've trimmed the end.",
                                   "The clip has been muted.", "The volume is now at half.", "I undid that.",
                                   "I split it at 10 seconds.", "I've sped it up."])
def test_the_new_words_are_claims_only_while_the_tools_are_offered(claim):
    assert agent.claims_change(claim, True)
    out, _ = chat([say(text=claim), say(text=claim)], None, message="hello")
    assert out["reply"] == agent.NOTHING_CHANGED_LINE


@pytest.mark.parametrize("fine", ["I can cut the first 3 seconds if you like.", "Nothing was cut.", "Should I cut it?",
                                  "I haven't muted it.", "Once it is cut, save it.", "What should I cut?", "Yes, the clip is muted.",
                                  "The video is split into 3 pieces."])
def test_words_that_claim_nothing_stay(fine):
    assert not agent.claims_change(fine, True)


def test_part_refused_is_told_by_the_app_and_never_by_the_model(desk):
    """gemma4:e4b once answered the app's note about it ("I understand. If I
    make a partial change ...") instead of the person."""
    mute = ("clip_update", {"clipId": "c1", "patch": {"muted": True}})
    for said in ("I muted it and cut the start.", "I understand. If I make a partial change, I will explain it.", ""):
        edits, _ = desk()
        out, asked = chat([say(mute, CUT), say(CUT), say(text=said)], edits.call)
        assert out["reply"] == f"{chat_tools.SAID}\n\n{chat_tools.WHOLE_PLAIN}" and len(asked) == 3
        edits.close()
    # A try that was refused and then worked, or was not needed, is no news.
    edits, _ = desk()
    out, _ = chat([say(("clips_split", {"clipIds": ["c1"], "time": 30}), CUT), say(SPLIT3), say(CUT),
                   say(text="I cut the first 3 seconds.")], edits.call)
    assert out["reply"] == "I cut the first 3 seconds."


def test_an_edit_made_after_a_note_is_told_by_the_app(desk):
    """gemma4:e4b added the title when reminded, then answered the reminder:
    "Got it. I'll make sure my replies accurately reflect the tools used"."""
    edits, _ = desk()
    out, _ = chat([say(text="I added the title."), say(("title_add", {"start": 0, "style": {"content": "GO"}})),
                   say(text="Got it. I'll make sure my replies reflect the tools used.")], edits.call,
                  message="add a title that says GO")
    assert out["reply"] == "The title was added."


def test_only_refused_and_a_false_claim_says_why(desk):
    edits, screen = desk(document(c9=picture("top", 4, 3, kittyVoice={"id": "v"})))
    out, asked = chat([say(SPLIT3), say(text="I cut the first 3 seconds.")], edits.call)
    assert out["reply"] == ("The cut or speed change wasn't made: the video has a "
                            "voice-over that would no longer fit the picture, but you can do it by hand in the editor.")
    assert len(asked) == 2 and screen.rev == 0


def test_a_reply_to_the_apps_note_is_not_shown():
    for second in ("Understood. I will only say what a tool did.", "I muted it. Understood."):
        out, _ = chat([say(text="I muted it."), say(text=second)], None, message="hello")
        assert out["reply"] == agent.NOTHING_CHANGED_LINE


def test_a_removal_and_then_a_split_is_not_called_only_a_split(desk):
    edits, screen = desk()

    def call(name, args):                           # "rest": the piece left after the cut
        return edits.call(name, {**args, "clipIds": ids(screen) if args["clipIds"] == ["rest"] else args["clipIds"]})

    last = "I cut the first 3 seconds and split the rest."
    out, _ = chat([say(SPLIT3), say(CUT), say(("clips_split", {"clipIds": ["rest"], "time": 8})), say(text=last),
                   say(text="Understood.")], call)
    assert out["reply"] == last and len(pieces(screen)) == 2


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
    assert not agent.names_another_clip(PLACE, "cut this clip 6 seconds in")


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
        return chat(made, call_tool, message=message, editing=kw.get("editing", frozenset()))[0]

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
    out = route("cut the first 3 seconds", screen, turns=[say(SPLIT3), say(CUT), say(text="I cut it.")])
    assert pieces(screen) == [(0.0, 17.0)] and out["edit_line"] == {"steps": 2} and out["reply"] == "I cut it."
    assert set(chat_tools.NAMES) <= {t["name"] for t in route.seen["tools"]}
    assert route.seen["editing"] == E and "Its pieces are c1" in route.seen["facts"]
    out = route("undo that", screen, turns=[say(("edit_undo", {})), say(text="It is taken back.")])
    assert pieces(screen) == [(0.0, 20.0)] and "edit_line" not in out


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
        for name, args in ((SPLIT3), (CUT), ("title_add", {"start": 0, "style": {"content": "LETS GO"}})):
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
        middle = chat_tools.main_pieces(window.read(PID, "").document)[1]["id"]
        edits.call("clips_remove", {"clipIds": [middle], **sent})
        assert lane("game") == lane("cam") == [(0.0, 2.5), (2.5, 6.0)]
        # A title at the end stays inside.
        edits.call("title_add", {"start": 8.5, "style": {"content": "BYE"}})
        view = window.read(PID, "").document
        assert max(c["start"] + c["duration"] for c in view["timelines"][0]["clips"]) == pytest.approx(8.5, abs=0.02)
        assert any(c["kind"] == "text" and c["start"] == pytest.approx(4.5, abs=0.02)
                   for c in view["timelines"][0]["clips"])
        edits.close()
