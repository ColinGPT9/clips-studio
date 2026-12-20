"""AI Chat never leaves out a channel the person named (server/channel_ask.py).

A scripted model over the app's own chat route, the real tools and the real
WoopSocial code, against stand-ins on 127.0.0.1.
"""

import io
import json
import shutil
import sys
import urllib.error
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("yaml")

from fakes.publish_env import close_env, make_env

from publish import targets
from publish import woopsocial as ws
from publish.errors import RateLimited
from server import agent, mcp
from server import uploadpost_service as up
from server import woopsocial_service as woop
from server import youtube_service as yt
from server.channel_ask import ChannelAsk, names_in

ROOT = Path(__file__).resolve().parent.parent
BOTH = "YouTube channel2 and TikTok"


class Model:
    """Ollama with a script: a dict is a schedule_clips_plan call, a pair is
    (tool, arguments), a list is several calls in one turn, text is a reply."""

    def __init__(self, script):
        self.script, self.told = list(script), []

    def get(self, url, timeout=None):
        return _Resp({"models": [{"name": "gemma4:e4b", "modified_at": "2026-11-01"}]})

    def post(self, url, json=None, timeout=None):
        if "chat" not in url:
            return _Resp({"capabilities": ["completion", "tools"]})
        if json.get("format"):
            return _Resp({"message": {"role": "assistant", "content": '{"did": false}'}})
        self.told = [m["content"] for m in json["messages"] if m["role"] == "tool"]
        step = self.script.pop(0)
        if isinstance(step, str):
            return _Resp({"message": {"role": "assistant", "content": step}})
        calls = [("schedule_clips_plan", c) if isinstance(c, dict) else c
                 for c in (step if isinstance(step, list) else [step])]
        return _Resp({"message": {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": n, "arguments": a}} for n, a in calls]}})


class _Resp:
    status_code = 200

    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body

    def raise_for_status(self):
        return None


class Chat:
    def __init__(self, client, env, clip, monkeypatch):
        self.client, self.env, self.clip, self.monkeypatch = client, env, clip, monkeypatch
        self.history = []

    def say(self, message, *script):
        self.model = Model([{**s, "clip_ids": [self.clip]} if isinstance(s, dict) else s for s in script])
        self.monkeypatch.setitem(sys.modules, "requests", self.model)
        r = self.client.post("/agent/chat", json={"message": message, "history": self.history,
                                                  "model": "ollama/gemma4:e4b"})
        assert r.status_code == 200, r.text
        out = r.json()
        # As the window sends it (lib/assistantChat.ts historyFor).
        self.history += [{"role": "user", "content": message},
                         {"role": "assistant", "content": out["reply"],
                          "steps": [{"tool": s["tool"], "ok": not s["result"].startswith("That was refused")}
                                    for s in out["steps"]]}]
        return out


@pytest.fixture
def chat(tmp_path, monkeypatch):
    pytest.importorskip("numpy")
    pytest.importorskip("yt_dlp")
    from fastapi.testclient import TestClient

    from core.state import StateDB
    from llm.signin import catalog as signin
    from main import BUNDLED_CONFIG, load_config
    from server.api import create_app

    env = make_env(tmp_path, monkeypatch, youtube_accounts=2)
    up.save_settings(env.db, {"enabled": False})
    settings = tmp_path / "settings.yaml"
    shutil.copy(ROOT / "config" / "settings.yaml", settings)
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(env.data_dir)
    config["llm"]["ollama_host"] = "http://127.0.0.1:1"
    monkeypatch.setattr(signin, "all_for", lambda data_dir: [])
    for module in (woop, up):
        monkeypatch.setattr(module, "has_key", lambda _d: True)
    client = TestClient(create_app(config, settings), base_url="http://127.0.0.1")
    # The app opens its own database: the settings and the clip go there.
    app_db = StateDB(env.data_dir / "state.db")
    env.db.close()
    env.db = app_db
    woop.save_settings(app_db, {"enabled": True})

    def request(method, path, body=None, timeout=None):
        r = client.request(method, path, json=body)
        if r.status_code >= 400:
            raise urllib.error.HTTPError(path, r.status_code, "refused", {}, io.BytesIO(r.content))
        return r.json()

    monkeypatch.setattr(mcp, "_request", request)
    yield Chat(client, env, env.clip(0), monkeypatch)
    close_env(env)


SILENT = {"platforms": ["youtube", "tiktok"]}
QUESTION = ("Nothing is planned yet. Which channel should this go to? Connected now: YouTube: @channel1, @channel2. "
            "Name one or more, or say all of them.")


def test_left_out_once_the_model_is_told_and_the_card_has_the_channel(chat):
    out = chat.say(f"Post the clip Need a Roll to {BOTH}", SILENT,
                   {**SILENT, "accounts": {"youtube": "channel2"}}, "Here is the plan.")
    assert out["plan"]["account_labels"] == {"youtube": "channel2", "tiktok": "tiktoker"}
    assert out["plan"]["accounts"] == {"youtube": "acct2"}
    told = chat.model.told[0]
    assert told.startswith("That was refused: the person named @channel2, but this plan says nothing")
    assert "YouTube: @channel1, @channel2" in told and '"all"' in told and "TikTok:" not in told
    assert out["reply"] == "Here is the plan." and "which_channel" not in out


def test_left_out_twice_there_is_no_card_and_ai_chat_asks(chat):
    out = chat.say(f"Post the clip Need a Roll to {BOTH}", SILENT, SILENT, "never asked for")
    assert out["plan"] is None and out["reply"] == QUESTION
    assert out["which_channel"] == {"channels": {"YouTube": ["channel1", "channel2"]}, "default": "", "before": ""}
    assert chat.model.script == ["never asked for"]
    assert not chat.env.woop.posts
    # The answer to that question, left out again: never every channel.
    out = chat.say("the second one", SILENT, SILENT)
    assert out["plan"] is None and out["reply"] == QUESTION
    assert "was asked which channel and has answered" in chat.model.told[0]
    out = chat.say("all of them", SILENT, {**SILENT, "accounts": {"youtube": "all"}}, "Planned.")
    assert out["plan"]["account_labels"]["youtube"] == "channel1, @channel2"
    # That is settled: the next ask names no channel and works as always.
    out = chat.say("now the same clip to YouTube", {"platforms": ["youtube"]}, "Planned.")
    assert out["plan"]["account_labels"]["youtube"] == "channel1, @channel2"


def test_told_and_then_no_new_plan_still_asks(chat):
    out = chat.say(f"Post it to {BOTH}", SILENT, "Your plan is ready, press its button.")
    assert out["plan"] is None and out["reply"] == QUESTION
    # The model asking it in its own words is left as it is.
    own = "¿Canal channel1 o channel2?"
    assert chat.say(f"Post it to {BOTH}", SILENT, own)["reply"] == own


def test_everywhere_except_a_channel(chat):
    out = chat.say("Post it to YouTube everywhere except @Channel1", {"platforms": ["youtube"]},
                   {"platforms": ["youtube"], "accounts": {"youtube": "channel2"}}, "Planned.")
    assert out["plan"]["account_labels"] == {"youtube": "channel2"}
    out = chat.say("Post it to all my channels, channel1 and the other one", {"platforms": ["youtube"]},
                   {"platforms": ["youtube"], "accounts": {"youtube": "all"}}, "Planned.")
    assert out["plan"]["accounts"] == {}
    assert out["plan"]["account_labels"] == {"youtube": "channel1, @channel2"}


def test_a_channel_named_with_an_ordinary_word(chat):
    chat.env.woop.add_account("YOUTUBE", "clips")
    out = chat.say("post my clips to YouTube", {"platforms": ["youtube"]},
                   {"platforms": ["youtube"], "accounts": {"youtube": "all"}}, "Planned.")
    assert out["plan"]["account_labels"] == {"youtube": "channel1, @channel2, @clips"}
    out = chat.say("post this clip to YouTube", {"platforms": ["youtube"]}, "Planned.")
    assert out["plan"] and len(out["steps"]) == 1


def test_a_title_that_contains_a_channels_name(chat):
    ask = 'Post the clip "channel2 loses it" to YouTube'
    out = chat.say(ask, {"platforms": ["youtube"]},
                   {"platforms": ["youtube"], "accounts": {"youtube": "all"}}, "Planned.")
    assert out["plan"]["account_labels"] == {"youtube": "channel1, @channel2"}
    assert chat.say(ask, {"platforms": ["youtube"]}, {"platforms": ["youtube"]})["reply"] == QUESTION


def test_no_channel_named_or_only_one_connected_plans_at_once(chat):
    for message, args in (("Post it to YouTube and TikTok", SILENT), ("to tiktoker", {"platforms": ["tiktok"]}),
                          (f"Post it to {BOTH}", {**SILENT, "accounts": ["channel2", "tiktoker"]})):
        out = chat.say(message, args, "Planned.")
        assert out["plan"] and len(out["steps"]) == 1, message


def test_two_plans_in_one_turn_are_both_told_before_anything_is_asked(chat):
    good = {"platforms": ["youtube"], "accounts": {"youtube": "channel2"}}
    first = ("schedule_clips_plan", {"platforms": ["youtube"], "clip_ids": [chat.clip]})
    out = chat.say("Post it to channel2", [first, first], good, "Planned.")
    assert out["plan"]["account_labels"] == {"youtube": "channel2"}


def test_a_named_account_the_plan_does_not_post_to_is_not_dropped(chat):
    out = chat.say("Post it to tiktoker", {}, {"accounts": {"tiktok": "tiktoker"}}, "Planned.")
    assert out["plan"]["platforms"] == ["tiktok"]


def test_the_name_from_the_ask_before_a_question_still_counts(chat):
    chat.say(f"Post a clip to {BOTH}", "Which clip do you mean?")
    out = chat.say("the first one", SILENT, SILENT)
    assert out["plan"] is None and out["reply"] == QUESTION


def test_a_change_made_before_the_question_is_still_said(chat):
    out = chat.say("Call it Big Win and post it to channel2",
                   ("set_clip_text", {"clip_id": chat.clip, "title": "Big Win"}),
                   {"platforms": ["youtube"]}, {"platforms": ["youtube"]})
    assert out["which_channel"]["before"] and out["reply"].endswith(QUESTION)


def test_accounts_that_cannot_be_read_give_no_open_plan(chat, monkeypatch):
    def down(self, *a, **k):
        raise RateLimited("WoopSocial is busy.")

    monkeypatch.setattr(ws.WoopSocialClient, "social_accounts", down)
    out = chat.say(f"Post it to {BOTH}", SILENT, "I couldn't read your channels, ask again in a moment.")
    assert out["plan"] is None and "could not be read just now" in out["steps"][0]["result"]
    out = chat.say(f"Post it to {BOTH}", {**SILENT, "accounts": {"youtube": "channel2", "tiktok": "all"}}, "Planned.")
    assert out["plan"]["accounts"] == {"youtube": "channel2"}


# ---- the other publishing tools ---------------------------------------------


def _direct(monkeypatch, *, woop_on=True, profiles=()):
    answers = {
        "/youtube/status": {"enabled": True, "channel": {"id": "a", "title": "Main Show", "handle": "@mainshow"},
                            "accounts": [{"id": "a", "title": "Main Show", "handle": "@mainshow"},
                                         {"id": "b", "title": "Second Show", "handle": "@second"}]},
        "/woopsocial/status": {"enabled": woop_on, "has_key": True},
        "/woopsocial/connections": {"accounts": [{"platform": "youtube", "username": "mainshow", "id": "1"},
                                                 {"platform": "youtube", "username": "third", "id": "2"}]},
        "/uploadpost/status": {"enabled": bool(profiles)},
        "/uploadpost/profiles": {"profiles": [{"username": p} for p in profiles]},
    }
    return lambda method, path, *a: answers[path]


def test_the_direct_youtube_plan_never_replaces_the_named_channel(monkeypatch):
    ask = ChannelAsk("post it to Second  Show", [], _direct(monkeypatch, woop_on=False))
    ask.next_turn()
    assert "always uploads to the default YouTube channel, @Main Show." in ask.check("publish_plan", {"clip_ids": [1]})
    assert "Uploads to YouTube go to your default channel, @Main Show." in ask.question()
    ask = ChannelAsk("post it to @third", [], _direct(monkeypatch))
    assert "Use schedule_clips_plan with that channel" in ask.check("publish_plan", {"clip_ids": [1]})
    ask = ChannelAsk("post it to @mainshow", [], _direct(monkeypatch))
    assert ask.check("publish_plan", {"clip_ids": [1]}) is None
    assert ask.note == "This goes to @Main Show, your default YouTube channel."
    ask = ChannelAsk("post it to YouTube", [], _direct(monkeypatch))
    assert ask.check("publish_plan", {"clip_ids": [1]}) is None and ask.note == ""


def test_a_direct_plan_for_the_named_default_channel_says_where_it_goes(chat, monkeypatch):
    yt.save_settings(chat.env.db, {"enabled": True})
    yt.save_accounts(chat.env.db, [{"id": "a", "title": "Main Show", "default": True}, {"id": "b", "title": "Other"}])
    from core import secrets

    monkeypatch.setattr(secrets, "has", lambda *a: True)
    plan = ("publish_plan", {"clip_ids": [chat.clip]})
    out = chat.say("upload it to Main Show", plan, "Planned.")
    assert "This goes to @Main Show, your default YouTube channel." in out["plan"]["warnings"]
    out = chat.say("upload it to Other", plan, plan)
    assert out["plan"] is None and out["which_channel"]["channels"]["YouTube"][:2] == ["Main Show", "Other"]


def test_a_named_upload_post_profile_is_not_ignored(monkeypatch):
    request = _direct(monkeypatch, profiles=("clips-kitty", "second-channel"))
    ask = ChannelAsk("post it from second-channel", [], request)
    assert "the person named @second-channel" in ask.check("schedule_clips_plan", {"clip_ids": [1]})
    assert ChannelAsk("post it", [], request).check("schedule_clips_plan", {"clip_ids": [1]}) is None
    # Upload-Post's own tool is never the model's: refused before anything.
    assert "uploadpost_publish" in agent.HUMAN_ONLY


# ---- the names --------------------------------------------------------------


@pytest.mark.parametrize("text,found", [
    ("to CHANNEL2.", ["channel2"]), ("to @channel2, please", ["channel2"]), ("channel2's page", ["channel2"]),
    ("channel22 and mychannel2", []), ("gamer two only", ["gamer two"]), ("gamer", ["gamer"]),
    ("gamer and Gamer  Two", ["gamer two", "gamer"]), ("发到channel2频道", ["channel2"]), ("发到游戏吧", ["游戏"]),
    ("канал Игры!", ["игры"]), ("", []), ("c++ wins", ["c++"]),
])
def test_only_the_exact_names(text, found):
    assert names_in(text, ["channel2", "gamer", "gamer two", "游戏", "игры", "c++", ""]) == found


def test_all_said_out_loud_is_not_the_same_as_nothing_said():
    assert targets.read_accounts({"youtube": "ALL"}) == {}
    assert targets.read_accounts({"youtube": "ALL", "tiktok": ""}, keep_all=True) == {"youtube": ["all"]}
    assert targets.read_accounts({}, keep_all=True) == {}


# ---- the schedule with every service switched off ---------------------------


def test_the_schedule_is_there_with_every_service_off(chat):
    db = chat.env.db
    chat.env.publish([chat.clip])
    db.record_clip_publish(chat.clip, "youtube", {"state": "failed"})
    woop.save_settings(db, {"enabled": False})
    posts = chat.client.get("/publish/schedule").json()["posts"]
    assert [p["state"] for p in posts] == ["failed"]
    r = chat.client.post("/publish/retry", json={"clip_id": chat.clip})
    assert r.json()["detail"].startswith("WoopSocial is switched off")
    assert chat.client.post("/publish/sync", json={}).status_code == 404


def test_the_window_says_one_clip_once_and_asks_in_its_own_language(tmp_path):
    from test_ui_assistant_chat import UI, _run

    out = _run(tmp_path, """
      const name = (id) => `"Clip ${id}"`; const tr = (s) => s;
      return [m.scheduledWords({started: [{clip_id: 1}], skipped: [{clip_id: 1, reason: 'waiting on YouTube.'}]}, name, tr),
              m.scheduledWords({started: [{clip_id: 1}, {clip_id: 2}], skipped: [{clip_id: 3, reason: 'no file.'}]}, name, tr),
              m.channelQuestion(data, tr)]""",
               {"channels": {"YouTube": ["channel1", "channel2"]}, "default": "", "before": ""})
    assert out == ['Scheduled 1 clip. Not on every platform, "Clip 1": waiting on YouTube.',
                   'Scheduled 2 clips. Skipped "Clip 3": no file.', QUESTION]
    clips = (UI / "pages" / "ClipStudio.tsx").read_text(encoding="utf-8")
    assert "publishSetup.schedule && (" in clips
    assert json.dumps(QUESTION)[1:40] in (UI / "lib" / "assistantChat.ts").read_text(encoding="utf-8")
