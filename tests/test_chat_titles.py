"""AI Chat changes and removes titles of the open video (kitty_editor/
chat_titles.py, chat_tools.py) and keeps to what was asked (server/agent.py):
which title, what is sent to the editor, and the words of the reply.

The editor and the model are stand-ins, as in tests/test_chat_edits.py; the
last test runs the real editor, where one is installed."""

import copy
import json

import pytest
from test_chat_edits import (
    CUT3,
    PID,
    _real_window,
    chat,
    desk,  # noqa: F401  (a fixture)
    picture,
    pieces,
    say,
    words,
)
from test_chat_edits import document as a_clip

from kitty_editor import chat_titles, chat_tools
from kitty_editor import doc as docs
from server import agent

GO = {"c9": words("top", 0, 3, "LETS GO")}
TWO = {**GO, "c10": words("top", 10, 3, "GG")}
OFF, CHANGE = ("title_remove", {}), "title_change"


def document(**items):
    return a_clip(**copy.deepcopy(items))


def titles(screen):
    tab = docs.view(screen.raw)["timelines"][0]
    return [(chat_titles.words_of(c), chat_titles.color_of(c), chat_titles.place_of(c), round(c["start"], 2),
             round(c["duration"], 2), c["text"]["fontSize"]) for c in chat_titles.titles(tab)]


def about(*what):
    """The looks of a model that reads the message as `what`."""
    return {"acts": lambda said, there: set(what), "which": lambda *a: [], "words": lambda *a: True}


# ---- what is offered -------------------------------------------------------------------------------

def test_the_tools_are_offered_only_while_the_video_has_a_title(desk):  # noqa: F811
    edits, _ = desk()
    assert [t["name"] for t in edits.tools] == list(chat_tools.NAMES)
    assert "title_change" not in edits.facts and chat_tools.LINE_TITLE in edits.facts       # the prompt as it was
    edits.close()
    edits, _ = desk(document(**GO))
    assert [t["name"] for t in edits.tools] == [*chat_tools.NAMES, "title_change", "title_remove"]
    assert '"LETS GO" from 0 to 3 s, white, middle' in edits.facts


def test_a_caption_or_an_animation_is_no_title(desk):  # noqa: F811
    held = words("top", 5, 1, "heard", kittyLookLink="y")
    edits, screen = desk(document(c8=held, c7=picture("top", 4, 3, kittyAnimation="a.mov")))
    assert edits.titles() == [] and [a["name"] for a in edits.animations()] == ["clip"]
    text, extra = edits.call(*OFF)
    assert text == "That was refused: There is no title in this video." and extra["stop"] and screen.rev == 0


def test_an_editor_without_the_command_offers_no_titles(desk, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FAKE_MCP_DROP", "edit_apply")
    edits, _ = desk(document(**GO))
    assert "title_change" not in edits.names and edits.titles() == [] and "title_remove" not in edits.facts


# ---- one change ------------------------------------------------------------------------------------

@pytest.mark.parametrize(("asked", "now", "line"), [
    ({"color": "red"}, ("LETS GO", "red", "middle", 0, 3, 0.09), 'The title "LETS GO" is red now.'),
    ({"color": "#F80"}, ("LETS GO", "orange", "middle", 0, 3, 0.09), 'The title "LETS GO" is orange now.'),
    ({"size": "bigger"}, ("LETS GO", "white", "middle", 0, 3, 0.1215), 'The title "LETS GO" is bigger now.'),
    ({"size": "much smaller"}, ("LETS GO", "white", "middle", 0, 3, 0.045), 'The title "LETS GO" is smaller now.'),
    ({"place": "top"}, ("LETS GO", "white", "top", 0, 3, 0.09), 'The title "LETS GO" is at the top now.'),
    ({"words": "GG"}, ("GG", "white", "middle", 0, 3, 0.09), 'The title "LETS GO" says "GG" now.'),
    ({"start": 5}, ("LETS GO", "white", "middle", 5, 3, 0.09), 'The title "LETS GO" shows from 5 to 8 s now.'),
    ({"seconds": 6}, ("LETS GO", "white", "middle", 0, 6, 0.09), 'The title "LETS GO" shows from 0 to 6 s now.'),
    ({"start": 18, "seconds": 9}, ("LETS GO", "white", "middle", 18, 2, 0.09),
     'The title "LETS GO" shows from 18 to 20 s now.')])
def test_a_change_is_one_step_and_told_from_the_project(desk, asked, now, line):  # noqa: F811
    edits, screen = desk(document(**GO))
    out, _ = chat([say((CHANGE, asked))], edits.call, "x", **about("change_title"))
    assert titles(screen) == [now] and out["reply"] == line and len(screen.undos) == 1 and edits.steps() == 1
    assert pieces(screen) == [(0.0, 20.0)]


def test_several_settings_are_one_step(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    edits.call(CHANGE, {"color": "red", "size": "bigger", "place": "bottom", "seconds": 4})
    assert titles(screen) == [("LETS GO", "red", "bottom", 0, 4, 0.1215)] and len(screen.undos) == 1
    assert len(edits.lines()) == 4


def test_what_nobody_asked_for_stays(desk):  # noqa: F811
    raw = document(**GO)
    raw["items"]["c9"]["content"]["title"].update(stroke_width=0.01, font_weight=400.0, italic=True)
    edits, screen = desk(raw)
    edits.call(CHANGE, {"color": "blue"})
    assert screen.raw["items"]["c9"]["content"]["title"] == {
        "content": "LETS GO", "stroke_width": 0.01, "font_weight": 400.0, "italic": True, "color": "#0000ff"}


def test_a_look_that_is_not_known_is_never_lost(desk):  # noqa: F811
    raw = document(**GO)
    raw["items"]["c9"]["content"]["title"]["glow"] = 3
    edits, screen = desk(raw)
    assert chat_titles.OWN_LOOK in edits.call(CHANGE, {"color": "blue"})[0] and screen.rev == 0


@pytest.mark.parametrize(("asked", "said"), [
    ({"color": "shiny"}, chat_titles.NOT_A_COLOR), ({"place": "left"}, chat_titles.NOT_A_WISH),
    ({"size": "14"}, chat_titles.NOT_A_WISH), ({}, chat_titles.NOT_A_WISH), ({"seconds": "long"}, chat_titles.NOT_A_TIME),
    ({"start": 30}, "The video ends at 20 s, so a title can't start at 30 s.")])
def test_what_is_not_clear_changes_nothing(desk, asked, said):  # noqa: F811
    edits, screen = desk(document(**GO))
    assert edits.call(CHANGE, asked)[0] == f"That was refused: {said}" and screen.rev == 0


def test_a_title_that_is_so_already_is_told(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    out, _ = chat([say((CHANGE, {"color": "white"}))], edits.call, "make it white", **about("change_title"))
    assert out["reply"] == 'The title "LETS GO" is like that already.' and screen.rev == 0


def test_the_same_change_is_not_made_twice_in_a_reply(desk):  # noqa: F811
    """"2 seconds longer" was 5 and then 7 after the look back."""
    edits, screen = desk(document(**GO))
    chat([say((CHANGE, {"seconds": 5})), say((CHANGE, {"seconds": 7}))], edits.call, "x", **about("change_title"))
    assert titles(screen)[0][4] == 5 and len(screen.undos) == 1


def test_new_words_sent_as_the_name(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    edits.call(CHANGE, {"title": "HELLO"})
    assert titles(screen)[0][0] == "HELLO"


def test_the_relay_takes_nothing_else_as_a_title_change(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    window = edits.window
    for command in ({"op": "batch", "commands": [{"op": "removeClips", "clipIds": ["c1"]}]},
                    {"op": "updateClip", "clipId": "c9", "patch": {"muted": True}}, {"op": "batch", "commands": [{"op": "undo"}]}):
        window.titling = frozenset({"c9"})
        with pytest.raises(chat_tools.No):
            window._title_command(command)
    window.titling = frozenset()
    with pytest.raises(chat_tools.automation.EditorError):
        edits._session.tool("edit_apply", path=window.path, command={"op": "removeClips", "clipIds": ["c9"], "ripple": False})
    assert screen.rev == 0


# ---- removing, and which one -----------------------------------------------------------------------

def test_removing_the_only_title(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    out, _ = chat([say(OFF)], edits.call, "remove the title", **about("remove_title"))
    assert titles(screen) == [] and out["reply"] == 'The title "LETS GO" was removed.' and edits.steps() == 1
    assert set(screen.raw["items"]) == {"c1", "c2", "c3"}


@pytest.mark.parametrize(("tool", "acts", "line"), [
    (OFF, "remove_title", 'Which title should go: "LETS GO" or "GG"?'),
    ((CHANGE, {"color": "red"}), "change_title", 'Which title should change: "LETS GO" or "GG"?')])
def test_with_two_titles_it_asks_and_changes_nothing(desk, tool, acts, line):  # noqa: F811
    edits, screen = desk(document(**TWO))
    out, asked = chat([say(tool)], edits.call, "the title", **about(acts))
    assert out["reply"] == line and screen.rev == 0 and len(asked) == 1


def test_the_title_whose_words_they_said(desk):  # noqa: F811
    look = {**about("remove_title"), "which": lambda message, said, there, new: agent.titles_meant(message, said, there, new, None)}
    edits, screen = desk(document(**TWO))
    # The model names the wrong one: the message decides.
    chat([say(("title_remove", {"title": "LETS GO"}))], edits.call, "remove the GG title", **look)
    assert [t[0] for t in titles(screen)] == ["LETS GO"]


def test_an_answer_to_which_title(desk):  # noqa: F811
    seen = []
    history = [{"role": "user", "content": "make the title red"},
               {"role": "assistant", "content": 'Which title should change: "LETS GO" or "GG"?'}]
    looks = {"acts": lambda said, there: seen.append(said) or {"change_title"},
             "which": lambda message, said, there, new: agent.titles_meant(message, said, there, new, None),
             "wish": lambda said, title, length: {"color": "red"} if "make the title red" in said and '"GG"' in title else {}}
    edits, screen = desk(document(**TWO))
    out, _ = chat([say(text="Okay!")], edits.call, "GG", wants="other", history=history, **looks)
    assert out["reply"] == 'The title "GG" is red now.' and titles(screen)[0][1] == "white"
    assert seen[0].startswith("The person wrote:\nmake the title red\nThe assistant asked back:\nWhich title")


def test_the_model_may_do_what_the_answer_says(desk):  # noqa: F811
    history = [{"role": "user", "content": "remove the title"},
               {"role": "assistant", "content": 'Which title should go: "LETS GO" or "GG"?'}]
    looks = {**about("remove_title"), "which": lambda message, said, there, new: agent.titles_meant(message, said, there, new, None)}
    edits, screen = desk(document(**TWO))
    out, _ = chat([say(("title_remove", {"title": "GG"}))], edits.call, "GG", wants="other", history=history, **looks)
    assert out["reply"] == 'The title "GG" was removed.' and len(titles(screen)) == 1
    out, _ = chat([say(OFF), say(text="All right.")], edits.call, "never mind", wants="other", history=history, **about("other"))
    assert len(titles(screen)) == 1 and out["steps"] == []


@pytest.mark.parametrize(("message", "new", "found"), [
    ("remove the gg title", "", ["GG"]), ("delete LETS GO and GG", "", ["LETS GO", "GG"]), ("remove the title", "", []),
    ("make LETS GO say GG", "GG", ["LETS GO"]), ("the eggs title", "", [])])
def test_titles_by_their_words(desk, message, new, found):  # noqa: F811
    edits, _ = desk(document(**TWO))
    assert [chat_titles.words_of(c) for c in chat_titles.by_words(edits.titles(), message, new)] == found


def test_longer_words_are_not_the_shorter_title_too(desk):  # noqa: F811
    edits, _ = desk(document(c9=words("top", 0, 3, "GG"), c10=words("top", 8, 3, "GG WP")))
    assert [chat_titles.words_of(c) for c in chat_titles.by_words(edits.titles(), "remove GG WP")] == ["GG WP"]


def test_two_titles_with_the_same_words(desk):  # noqa: F811
    raw = document(c8=words("top", 0, 3, "GG"), c9=words("top", 0, 3, "GG"))
    raw["items"]["c9"]["content"]["title"]["color"] = "#ff0000"
    edits, screen = desk(raw)
    assert edits.call(*OFF)[0].endswith('Which title should go: "GG" at 0 s, white or "GG" at 0 s, red?')
    # Their words say nothing then: the model is asked which.
    look = iter([{"which": "one"}, {"titles": [2]}])
    assert agent.titles_meant("remove the red GG", "x", edits.titles(), "", lambda p, s: json.dumps(next(look))) == ["c9"]


def test_which_title_is_read_in_two_looks(desk):  # noqa: F811
    there = desk(document(**TWO))[0].titles()

    def look(*answers):
        left = list(answers)
        return lambda prompt, shape: json.dumps(left.pop(0))

    assert agent.titles_meant("x", "x", there, "", look({"which": "all"})) == ["c9", "c10"]
    assert agent.titles_meant("x", "x", there, "", look({"which": "not_said"})) == []
    assert agent.titles_meant("x", "x", there, "", look({"which": "one"}, {"titles": [2]})) == ["c10"]
    assert agent.titles_meant("x", "x", there, "", look({"which": "one"}, {"titles": [1, 2]})) == []


# ---- only what was asked ---------------------------------------------------------------------------

def test_an_animation_never_goes_for_a_title(desk):  # noqa: F811
    edits, screen = desk(document(**GO, c7=picture("top", 4, 3, kittyAnimation="a.mov")))
    ran = []

    def call(name, args):
        ran.append(name)
        return edits.call(name, args)

    out, _ = chat([say(("remove_animations", {"clip_id": 12}))], call, "remove the title", editing=edits, **about("remove_title"))
    assert "remove_animations" not in ran and titles(screen) == [] and "c7" in screen.raw["items"]
    assert out["reply"] == 'The title "LETS GO" was removed.'


def test_without_a_title_the_animation_with_words_is_asked_about(desk, monkeypatch):  # noqa: F811
    monkeypatch.setattr(chat_tools, "_animation_words", lambda data_dir, file: "KAI")
    raw = document(c7=picture("top", 4, 3, kittyAnimation="a.mov"))
    raw["items"]["c7"]["name"] = "Animation: lower third"
    edits, screen = desk(raw)
    for turn in (say(("remove_animations", {"clip_id": 12})), say(text="The title is gone.")):
        out, _ = chat([turn], edits.call, "remove the title", **about("remove_title"))
        assert out["reply"] == 'There is no title in this video. Should the animation "lower third" go instead?'
    assert screen.rev == 0
    monkeypatch.setattr(chat_tools, "_animation_words", lambda data_dir, file: "")
    assert chat([say(text="Gone.")], edits.call, "remove the title", **about("remove_title"))[0]["reply"] == chat_titles.NO_TITLE


def test_the_model_is_told_once_which_tool_takes_an_animation_off(desk):  # noqa: F811
    edits, _ = desk(document(**GO, c7=picture("top", 4, 3, kittyAnimation="a.mov")))
    ran = []
    _, asked = chat([say(text="Which title?"), say(("remove_animations", {"clip_id": 12}))],
                    lambda n, a: ran.append(n) or ("Removed.", None), "delete the lower third", editing=edits, **about("remove_animation"))
    assert ran == ["remove_animations"] and asked[1][-1]["content"] == agent.WANTS_IT_OFF
    _, asked = chat([say(text="Which title?")] * 4, edits.call, "delete the lower third", **about("remove_animation"))
    assert sum(m.get("content") == agent.WANTS_IT_OFF for m in asked[-1]) == 1


@pytest.mark.parametrize(("color", "now"), [("red", "red"), ("#0f0", "green"), ("shiny", "white")])
def test_a_new_titles_colour_by_its_name(desk, color, now):  # noqa: F811
    edits, screen = desk()
    edits.call("title_add", {"start": 5, "style": {"content": "WOW", "color": color}})
    assert titles(screen)[0][1] == now


def test_a_title_tool_for_an_animation_is_told_the_right_one(desk):  # noqa: F811
    edits, screen = desk(document(**GO, c7=picture("top", 4, 3, kittyAnimation="a.mov")))
    _, asked = chat([say(OFF)], edits.call, "delete the lower third", **about("remove_animation"))
    assert asked[1][-1]["content"] == agent.WANTS_IT_OFF and screen.rev == 0


def test_a_number_in_the_words_is_no_time():
    def wish(message, start):
        answers = iter([{"about": ["words"]}, {"words": "TOP 5", "start": start}])
        return agent.title_wished(f"The person wrote:\n{message}", "", 20, lambda p, s: json.dumps(next(answers)))

    assert wish("add a title TOP 5", 5) == wish("add a title TOP 5", 2) == {"words": "TOP 5"}
    assert wish("put TOP 5 on the screen at 15 seconds", 15) == {"words": "TOP 5", "start": 15}


def test_muting_a_title_mutes_the_video(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    out, _ = chat([say((CHANGE, {"color": "red"}), ("clip_update", {"clipId": "c9", "patch": {"muted": True}}))], edits.call,
                  "make the title red and mute it", **about("change_title", "sound"))
    assert screen.raw["items"]["c1"]["sound"]["muted"] and "sound" not in screen.raw["items"]["c9"]
    assert "The video's sound is now off." in out["reply"]


def test_the_words_an_animation_shows(tmp_path, monkeypatch):
    from video import hyperframes as hf

    known = [{"id": "TXT", "type": "string"}, {"id": "SUB", "type": "string", "role": "content"}, {"id": "bg", "type": "string"},
             {"id": "n", "type": "number"}, {"id": "ease", "type": "string", "role": "style"}]
    monkeypatch.setattr(hf, "known_variables", lambda name: known)
    monkeypatch.setattr(hf, "read_record", lambda folder, file: {"effect": "x", "variables": {
        "TXT": "KAI", "SUB": "\u00a0", "bg": "#ff0000", "n": 3, "ease": "power"}})
    assert chat_tools._animation_words(tmp_path, "a.mov") == "KAI"
    monkeypatch.setattr(hf, "read_record", lambda folder, file: None)
    assert chat_tools._animation_words(tmp_path, "a.mov") == ""


def test_a_title_is_never_put_over_the_one_that_should_change(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    out, asked = chat([say(("title_add", {"start": 0, "style": {"content": "Your text", "color": "red"}})),
                       say((CHANGE, {"color": "red"}))], edits.call, "make the title red", **about("change_title"))
    assert titles(screen) == [("LETS GO", "red", "middle", 0, 3, 0.09)] and out["reply"] == 'The title "LETS GO" is red now.'
    assert asked[1][-1]["content"] == agent.WANTS_CHANGE and [s["tool"] for s in out["steps"]] == [CHANGE]


def test_make_it_say_is_no_second_title(desk):  # noqa: F811
    looks = {**about("new_title"), "other": lambda said, there: there == ["LETS GO"], "wish": lambda *a: {"words": "GG"}}
    edits, screen = desk(document(**GO))
    chat([say(("title_add", {"start": 0, "style": {"content": "GG"}})), say((CHANGE, {"words": "GG"}))], edits.call, "make it say GG", **looks)
    assert [t[0] for t in titles(screen)] == ["GG"]
    edits.close()
    edits, screen = desk(document(**GO))
    chat([say(text="Okay!")], edits.call, "make it say GG", **looks)
    assert [t[0] for t in titles(screen)] == ["GG"]
    edits.close()
    edits, screen = desk(document(**GO))
    chat([say(("title_add", {"start": 0, "style": {"content": "GG"}}))], edits.call, "add GG", **{**looks, "other": lambda *a: False})
    assert sorted(t[0] for t in titles(screen)) == ["GG", "LETS GO"]
    assert agent.other_words("x", ["A"], lambda p, s: '{"title": "other_words"}') and not agent.other_words("x", ["A"], lambda p, s: "")


def test_a_time_the_model_left_out_is_read_again(desk):  # noqa: F811
    edits, screen = desk()
    add, asked = ("title_add", {"start": 0, "style": {"content": "TOP 5"}}), []

    def wish(said, title, length):
        asked.append(said)
        return {"words": "TOP 5", "start": 15}

    chat([say(copy.deepcopy(add))], edits.call, "put TOP 5 on the screen at 15 seconds", **about("new_title"), wish=wish)
    assert titles(screen)[0][3] == 15 and len(asked) == 1
    chat([say(copy.deepcopy(add))], edits.call, "add a title TOP 5", **about("new_title"), wish=wish)
    assert len(asked) == 1


def test_a_wish_that_sounds_like_no_order(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    chat([say((CHANGE, {"words": "WOW"}))], edits.call, "it should say WOW", wants="other", **about("change_title"))
    assert titles(screen)[0][0] == "WOW"
    edits.close()
    edits, screen = desk(document(**GO))
    chat([say(text="Okay.")], edits.call, "it should say GG", wants="other", **about("change_title"), wish=lambda *a: {"words": "GG"})
    assert titles(screen)[0][0] == "GG"
    out, _ = chat([say((CHANGE, {"color": "red"})), say(text="LETS GO.")], edits.call, "what does the title say?", wants="other",
                  **about("question"))
    assert titles(screen)[0][1] == "white" and out["steps"] == []


def test_no_title_without_words_the_person_gave(desk):  # noqa: F811
    edits, screen = desk()
    out, _ = chat([say(("title_add", {"start": 0, "style": {"content": "Awesome"}}))], edits.call, "add a title",
                  **{**about("new_title"), "words": lambda *a: False})
    assert out["reply"] == agent.WHAT_WORDS and screen.rev == 0
    edits.call("title_add", {"start": 0})
    chat([say(("title_add", {"start": 0, "style": {"content": "Your text"}}))], edits.call, "add a title", **about("new_title"))
    assert "Your text" not in json.dumps(screen.raw)


def test_whether_the_words_are_given_is_read_from_the_message():
    assert not agent.words_given("x", lambda *a: '{"words": "no"}')
    assert agent.words_given("x", lambda *a: '{"words": "yes"}') and agent.words_given("x", lambda *a: "")


def test_a_refused_call_beside_a_title_ask_is_not_the_answer(desk):  # noqa: F811
    edits, screen = desk()
    out, _ = chat([say(("clip_update", {"clipId": "c1", "patch": {"text": None}}))], edits.call, "delete the title please",
                  **about("remove_title"))
    assert out["reply"] == chat_titles.NO_TITLE and out["steps"] == [] and screen.rev == 0


def test_a_cut_names_the_one_title_in_its_way(desk):  # noqa: F811
    edits, screen = desk(document(**TWO))
    out, _ = chat([say(CUT3)], edits.call)
    assert 'Say "remove the GG title", or cut first' in out["reply"] and screen.rev == 0
    edits.close()
    edits, screen = desk(document(**TWO, c11=words("top", 15, 2, "WOW")))
    assert 'the video has titles that' in edits.call(*CUT3)[0] and 'Say "remove all titles"' in edits.call(*CUT3)[0]


def test_a_title_is_not_touched_by_another_ask(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    out, asked = chat([say(OFF), say(text="")], edits.call, "remove the captions", **about("captions"))
    assert screen.rev == 0 and asked[1][-1]["content"] == agent.NOT_ABOUT_TITLE and out["reply"] == agent.BY_HAND["captions"]


def test_a_question_about_a_title_changes_nothing(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    out, _ = chat([say((CHANGE, {"color": "red"})), say(text='Ask me: "make the title red".')], edits.call,
                  "how do I make the title red?", judge=lambda *a: False, **about("question"))
    assert screen.rev == 0 and out["reply"] == 'Ask me: "make the title red".'


# ---- a model that calls nothing --------------------------------------------------------------------

def test_the_app_changes_the_title_when_the_model_only_talks(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    looks = {**about("change_title"), "wish": lambda said, title, length: {"color": "red", "size": "bigger"}}
    out, _ = chat([say(text="What do you want the title to say?")], edits.call, "make the title bigger and red", **looks)
    assert titles(screen) == [("LETS GO", "red", "middle", 0, 3, 0.1215)] and len(screen.undos) == 1
    assert out["reply"] == 'The title "LETS GO" is red now.\nThe title "LETS GO" is bigger now.'
    out, _ = chat([say(text="It is bold now.")], edits.call, "make it bold", **{**looks, "wish": lambda *a: {}})
    assert out["reply"].endswith(chat_titles.NOT_A_WISH) and len(screen.undos) == 1


def test_the_app_adds_the_title_when_the_model_only_talks(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    wish = {"words": "GG", "start": 10, "seconds": 2, "color": "red", "place": "top"}
    out, _ = chat([say(text="When?")], edits.call, "add a red title GG at the top",
                  **about("new_title"), wish=lambda said, title, length: wish if title == "" else None)
    assert titles(screen)[1][:5] == ("GG", "red", "top", 10, 2) and out["reply"].startswith('Added the title "GG" from 10 to 12 s.')
    out, _ = chat([say(text="What?")], edits.call, "add a title", **about("new_title"), wish=lambda *a: {"start": 3})
    assert out["reply"].endswith(agent.WHAT_WORDS) and len(titles(screen)) == 2


def test_the_wishes_are_read_in_two_looks():
    def look(*answers):
        left = list(answers)

        def ask(prompt, shape):
            asked.append(sorted(shape["properties"]))
            return json.dumps(left.pop(0))

        return ask

    asked = []
    assert agent.title_wished("x", '"GG"', 20, look({"about": ["color", "else"]}, {"color": "red"})) == {"color": "red"}
    assert asked == [["about"], ["color"]]
    assert agent.title_wished("x", '"GG"', 20, look({"about": ["else"]})) == {}
    assert agent.title_wished("x", "", 20, look({"about": ["start"]}, {"words": "GG", "start": 5})) == {"words": "GG", "start": 5}
    assert agent.title_wished("x", "", 20, lambda p, s: "no") is None


def test_changing_the_words_without_new_ones(desk):  # noqa: F811
    edits, screen = desk(document(**GO))
    out, _ = chat([say(text="Sure!")], edits.call, "change the title text", **about("change_title"),
                  wish=lambda *a: {"words": "LETS GO"})
    assert out["reply"] == chat_titles.NOT_A_WISH and screen.rev == 0


def test_yes_takes_the_animation_off(desk):  # noqa: F811
    edits, _ = desk(document(c7=picture("top", 4, 3, kittyAnimation="a.mov")))
    history = [{"role": "user", "content": "remove the title"},
               {"role": "assistant", "content": chat_titles.NO_TITLE_BUT.format(name="clip")}]
    ran = []
    _, asked = chat([say(("add_animation", {"effect": "clip"})), say(("remove_animations", {"clip_id": 12}))],
                    lambda n, a: ran.append(n) or ("Removed.", None), "yes", wants="other", history=history, editing=edits,
                    **about("remove_animation"))
    assert ran == ["remove_animations"] and asked[1][-1]["content"] == agent.WANTS_IT_OFF


def test_no_is_not_asked_the_same_again(desk, monkeypatch):  # noqa: F811
    monkeypatch.setattr(chat_tools, "_animation_words", lambda data_dir, file: "KAI")
    edits, screen = desk(document(c7=picture("top", 4, 3, kittyAnimation="a.mov")))
    history = [{"role": "user", "content": "remove the title"},
               {"role": "assistant", "content": chat_titles.NO_TITLE_BUT.format(name="clip")}]
    out, _ = chat([say(text="Okay.")], edits.call, "no", wants="other", history=history, judge=lambda *a: False,
                  **about("remove_title"))
    assert out["reply"] == "Okay." and screen.rev == 0


@pytest.mark.parametrize("act", sorted(agent.BY_HAND))
def test_what_it_cannot_do_is_said_with_where_it_is_done(desk, act):  # noqa: F811
    edits, screen = desk()
    out, asked = chat([say(text="Which one do you mean?")], edits.call, "x", **about(act))
    assert out["reply"] == agent.BY_HAND[act] and "?" not in out["reply"] and len(asked) == 1 and screen.rev == 0


def test_a_zoom_is_no_animation(desk):  # noqa: F811
    edits, _ = desk()
    ran = []
    out, _ = chat([say(("add_animation", {"effect": "zoom"}))], lambda n, a: ran.append(n) or ("Added.", None), "zoom in at 5",
                  editing=edits, **about("zoom"))
    assert ran == [] and out["reply"] == agent.BY_HAND["zoom"]
    chat([say(("add_animation", {"effect": "rain"}))], lambda n, a: ran.append(n) or ("Added.", None), "add rain",
         editing=edits, **about("other"))
    assert ran == ["add_animation"]


def test_a_pause_is_not_cut_by_guess(desk):  # noqa: F811
    edits, screen = desk()
    guess = ("cut_out", {"from": 6.5, "to": 7.5})
    out, _ = chat([say(guess)], edits.call, "cut the pause around 7 seconds", **about("silence"))
    assert out["reply"] == agent.BY_HAND["silence"] and screen.rev == 0
    # Read as a cut: the times are still nobody's. A length they gave is.
    out, _ = chat([say(guess)], edits.call, "cut the pause around 7 seconds", **about("cut"))
    assert out["reply"].startswith("Which part should go?") and screen.rev == 0
    out, _ = chat([say(("cut_out", {"from": 7, "to": 8}))], edits.call, "cut the pause around 7 seconds", **about("cut"))
    assert out["reply"].startswith("Which part should go?") and screen.rev == 0
    chat([say(("cut_out", {"from": 8, "to": 12}))], edits.call, "cut the middle 4 seconds", **about("cut"))
    assert screen.rev and pieces(screen) == [(0.0, 8.0), (8.0, 8.0)]
    edits.close()
    edits, screen = desk()
    # "The first second" is a part they named, without a number.
    chat([say(("cut_out", {"from": 0, "to": 1}))], edits.call, "cut the first second and everything after 18 seconds", **about("cut"))
    assert pieces(screen) == [(0.0, 19.0)]
    edits.close()
    edits, screen = desk()
    # A wrong first try is sent back as before, and the right cut is made.
    out, _ = chat([say(("cut_out", {"from": 10, "to": 12})), say(("cut_out", {"from": 0, "to": 5}))], edits.call,
                  "keep only what is after 5 seconds", meant=lambda *_: (False, [(0.0, 5.0)]), **about("cut"))
    assert pieces(screen) == [(0.0, 15.0)], out["reply"]
    edits.close()
    edits, screen = desk()
    # A cut, or times they wrote: made as before, and those need no look.
    out, _ = chat([say(("cut_out", {"from": 0, "to": 5}))], edits.call, "cut the first five seconds", **about("cut"))
    assert pieces(screen) == [(0.0, 15.0)]
    edits.close()
    edits, screen = desk()
    chat([say(("cut_out", {"from": 6, "to": 8}))], edits.call, "cut the pause from 6 to 8", acts=None)
    assert pieces(screen) == [(0.0, 6.0), (6.0, 12.0)]


def test_save_it_needs_no_model(desk, monkeypatch):  # noqa: F811
    edits, _ = desk()
    out, asked = chat([], edits.call, "save it", wants="other", **about("save"))
    assert out["reply"] == agent.BY_HAND["save"] and asked == []
    monkeypatch.setattr(edits.window, "of_clip", False)
    assert chat([], edits.call, "save it", wants="other", **about("save"))[0]["reply"] == agent.SAVE_FILE
    out, asked = chat([say(text="Press Save.")], edits.call, "how do I save it?", wants="other", **about("save"))
    assert out["reply"] == "Press Save." and len(asked) == 1


def test_a_question_back_needs_no_line_that_nothing_changed(desk):  # noqa: F811
    edits, _ = desk()
    back = "I can help with that. Which part is too long?"
    line = agent.NOTHING_CHANGED_LINE
    assert chat([say(text=back)] * 2, edits.call, "make it better", judge=lambda *a: False)[0]["reply"] == back
    # Not known for sure: the line stays.
    assert chat([say(text=back)] * 2, edits.call, "make it better")[0]["reply"].startswith(line)


def test_a_cut_that_is_in_gets_no_line_about_one_past_the_end(desk):  # noqa: F811
    edits, screen = desk()
    out, _ = chat([say(("cut_out", {"from": 15, "to": 20})), say(("cut_out", {"from": 15, "to": 20}))], edits.call,
                  "cut the last 5 seconds", meant=lambda *a: (False, [(15.0, 20.0)]))
    assert pieces(screen) == [(0.0, 15.0)] and out["reply"] == "Cut out 15-20 s.\nThe video is now 15 s long. It was 20 s."


def test_remove_the_title_and_cut(desk):  # noqa: F811
    edits, screen = desk(document(c9=words("top", 12, 3, "WOW")))
    out, _ = chat([say(OFF, CUT3)], edits.call, "remove the title and cut the first 3 seconds", **about("remove_title", "cut"))
    assert titles(screen) == [] and pieces(screen) == [(0.0, 17.0)] and edits.steps() == 3
    assert 'The title "WOW" was removed.' in out["reply"] and "Cut out 0-3 s." in out["reply"]


# ---- the real editor -------------------------------------------------------------------------------

def test_titles_with_the_real_editor(tmp_path, monkeypatch):
    with _real_window(tmp_path, monkeypatch, document(**TWO)) as (window, start):
        def now():
            return titles(type("S", (), {"raw": window.read(PID, "").raw}))

        begin = chat_tools.mark(window.read(PID, "").raw)
        edits = start()
        edits.aimed = ["c10"]
        change = {"words": "GG WP", "color": "red", "size": "bigger", "place": "top", "start": 6, "seconds": 5}
        assert edits.call(CHANGE, change)[1] == {"said": "The title was changed."}
        assert now() == [("LETS GO", "white", "middle", 0, 3, 0.09), ("GG WP", "red", "top", 6, 5, 0.1215)]
        assert edits.steps() == 1 and len(edits.lines()) == 5
        assert edits.call("title_remove", {})[1] == {"said": "The title was removed."}
        assert [t[0] for t in now()] == ["LETS GO"]
        edits.call("edit_undo", {})
        edits.call("edit_undo", {})
        edits.close()
        assert chat_tools.mark(window.read(PID, "").raw) == begin
