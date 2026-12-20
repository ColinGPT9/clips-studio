"""AI Chat's plan card: the person ticks the channels, and what is ticked when
the button is pressed is what gets posted.

A scripted model over the app's own chat route, the real tools and the real
WoopSocial code, against stand-ins on 127.0.0.1. The card's own rules
(lib/assistantChat.ts) run under Node.
"""

import io
import json
import shutil
import sys
import urllib.error
from pathlib import Path

import pytest
from test_ui_assistant_chat import UI, _run

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("yaml")

from fakes.publish_env import close_env, make_env

from publish import woopsocial as ws
from publish.errors import RateLimited
from server import mcp
from server import uploadpost_service as up
from server import woopsocial_service as woop
from server import youtube_service as yt
from server.agent import PLAN_LINE, history_line

ROOT = Path(__file__).resolve().parent.parent
BOTH = {"platforms": ["youtube", "tiktok"]}
OPEN = "More than one YouTube channel is connected, so nothing was posted. Tick the ones you want."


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

    def press(self, plan, ticks=None):
        """What the card's button sends (Assistant.tsx confirmPlan)."""
        accounts = dict(plan["accounts"])
        for platform, group in plan["channels"].items():
            accounts[platform] = [c["id"] for c in group if (c["ticked"] if ticks is None else c["name"] in ticks)]
        return self.client.post("/woopsocial/batch", json={
            "clip_ids": [i["clip_id"] for i in plan["items"]], "platforms": plan["platforms"],
            "per_day": plan["per_day"], "gap_hours": plan["gap_hours"], "accounts": accounts,
            "channel_rule": "card"})

    def posted(self):
        return [sorted(k["socialAccountId"] for k in p["socialAccountPosts"]) for p in self.env.woop.posts.values()]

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


def _ticked(out):
    """{platform: the ticked names} of the card's boxes."""
    return {p: [c["name"] for c in group if c["ticked"]] for p, group in out["plan"]["channels"].items()}


def _unreadable(m):
    def down(self, *a, **k):
        raise RateLimited("WoopSocial is busy.")

    m.setattr(ws.WoopSocialClient, "social_accounts", down)


# ---- what the card has ticked -----------------------------------------------


@pytest.mark.parametrize("accounts,ticked,posted", [
    ({"youtube": "channel2"}, ["channel2"], ["acct2", "acct3"]),
    (["channel2", "tiktoker"], ["channel2"], ["acct2", "acct3"]),
    ({"youtube": "channel1, @Channel2"}, ["channel1", "channel2"], ["acct1", "acct2", "acct3"]),
    ({"youtube": "all"}, ["channel1", "channel2"], ["acct1", "acct2", "acct3"]),
    ("all", ["channel1", "channel2"], ["acct1", "acct2", "acct3"]),
])
def test_the_channels_the_model_named_are_ticked_and_posted_to(chat, accounts, ticked, posted):
    out = chat.say("post it", {**BOTH, "accounts": accounts}, "It goes to @channel1.")
    assert _ticked(out) == {"youtube": ticked}   # TikTok has one account: nothing to tick
    assert out["reply"] == PLAN_LINE and len(out["steps"]) == 1
    assert len(chat.press(out["plan"]).json()["started"]) == 1
    assert chat.posted() == [posted]


@pytest.mark.parametrize("extra,note", [
    ({}, []),
    ({"accounts": {"tiktok": "tiktoker"}}, []),
    ({"accounts": {"youtube": "channel 2"}}, ["No connected YouTube channel is called channel 2."]),
    ({"accounts": {"youtube": ["channel2", "channel9"]}}, ["No connected YouTube channel is called channel9."]),
    ({"accounts": ["channel9"]}, ["No connected YouTube channel is called channel9."]),
])
def test_none_named_or_one_that_is_not_connected_ticks_nothing(chat, extra, note):
    out = chat.say("post it to YouTube channel2 and TikTok", {**BOTH, **extra}, "Planned for channel2.")
    assert _ticked(out) == {"youtube": []} and out["plan"]["warnings"] == note
    assert out["reply"] == PLAN_LINE and "no channel ticked yet" in out["steps"][0]["result"]
    # The button is off; a send all the same is refused, with the list.
    r = chat.press(out["plan"])
    assert r.status_code == 400 and r.json()["detail"] == OPEN
    assert not chat.posted()
    # The person ticks one.
    assert chat.press(out["plan"], ["channel1"]).status_code == 200
    assert chat.posted() == [["acct1", "acct3"]]


def test_several_channels_on_both_platforms(chat):
    chat.env.woop.add_account("TIKTOK", "tiktwo")
    out = chat.say("post it", {**BOTH, "accounts": {"youtube": "channel2"}}, "Planned.")
    assert _ticked(out) == {"youtube": ["channel2"], "tiktok": []}
    assert chat.press(out["plan"]).json()["detail"] == OPEN.replace("YouTube", "TikTok")
    out = chat.say("post it", {**BOTH, "accounts": ["channel2", "tiktwo"]}, "Planned.")
    assert _ticked(out) == {"youtube": ["channel2"], "tiktok": ["tiktwo"]}
    # Two accounts of one name: the person ticks the right one.
    chat.env.woop.add_account("TIKTOK", "tiktwo")
    out = chat.say("post it", {**BOTH, "accounts": {"youtube": "all", "tiktok": "tiktwo"}}, "Planned.")
    assert _ticked(out) == {"youtube": ["channel1", "channel2"], "tiktok": []}


def test_one_connected_channel_asks_nothing(chat):
    chat.env.woop.accounts[:] = [a for a in chat.env.woop.accounts if a["username"] != "channel1"]
    out = chat.say("post it", BOTH, "One clip to channel2 and TikTok.")
    assert out["plan"]["channels"] == {} and "plan_line" not in out
    assert out["reply"] == "One clip to channel2 and TikTok."
    assert out["plan"]["account_labels"] == {"youtube": "channel2", "tiktok": "tiktoker"}
    assert chat.press(out["plan"]).status_code == 200 and chat.posted() == [["acct2", "acct3"]]
    # Another channel than the only one: the card shows that platform with
    # its one channel unticked, and the button waits for it.
    out = chat.say("post it", {**BOTH, "accounts": {"youtube": "channel9"}}, "That channel isn't connected.")
    assert out["plan"]["channels"] == {"youtube": [{"id": "acct2", "name": "channel2", "ticked": False}]}
    assert "No connected YouTube channel is called channel9." in out["plan"]["warnings"]
    assert out["plan"]["accounts"] == {"tiktok": "acct3"} and out["reply"] == PLAN_LINE
    assert chat.press(out["plan"]).status_code == 400 and chat.posted() == [["acct2", "acct3"]]
    # Ticked: sent (this clip's first post still waits, so it is left out
    # and says why, as any second send of one clip does).
    r = chat.press(out["plan"], ticks=["channel2"])
    assert r.status_code == 200 and "already has a post waiting" in r.json()["skipped"][0]["reason"]


def test_a_changed_plan_never_keeps_the_older_cards_ticks(chat):
    out = chat.say("post it to channel2", {**BOTH, "accounts": {"youtube": "channel2"}}, "Planned.")
    assert _ticked(out) == {"youtube": ["channel2"]}
    out = chat.say("wait 3 hours between posts", {**BOTH, "gap_hours": 3}, "Planned for channel2.")
    assert _ticked(out) == {"youtube": []} and out["plan"]["gap_hours"] == 3
    out = chat.say("to channel1", {**BOTH, "gap_hours": 3, "accounts": {"youtube": "channel1"}}, "Planned.")
    assert _ticked(out) == {"youtube": ["channel1"]}
    # Two plans in one reply: the card is the last one's.
    two = [{**BOTH, "clip_ids": [chat.clip], "accounts": a} for a in ("all", ["channel2"])]
    out = chat.say("both, no: the second", two, "Ok.")
    assert _ticked(out) == {"youtube": ["channel2"]}


def test_accounts_unreadable_at_plan_time(chat, monkeypatch):
    with monkeypatch.context() as m:
        _unreadable(m)
        named = chat.say("post it", {**BOTH, "accounts": {"youtube": "channel2"}}, "For channel1.")
        everyone = chat.say("post it", {**BOTH, "accounts": "all"}, "For all.")
    for out in (named, everyone):
        assert out["plan"]["channels"] == {} and out["plan"]["accounts_read"] is False
        assert out["reply"] == PLAN_LINE
    # Read again at the press: a named channel goes there, an open one nowhere.
    r = chat.press(everyone["plan"])
    assert r.status_code == 400 and r.json()["detail"] == OPEN and not chat.posted()
    # TikTok's channel wasn't known when the plan was made, so it is ticked
    # first (the boxes follow, freshChannels): never sent by itself.
    r = chat.press(named["plan"])
    assert r.status_code == 400 and r.json()["detail"].startswith("Tick the TikTok channel on the card first.")
    assert not chat.posted()
    ticked = {**named["plan"], "accounts": {**named["plan"]["accounts"], "tiktok": "acct3"}}
    assert chat.press(ticked).status_code == 200 and chat.posted() == [["acct2", "acct3"]]


def test_gone_or_unreadable_at_the_press_posts_nothing(chat, monkeypatch):
    plan = chat.say("post it", {**BOTH, "accounts": {"youtube": "all"}}, "Planned.")["plan"]
    with monkeypatch.context() as m:
        _unreadable(m)
        assert "nothing was posted" in chat.press(plan).json()["detail"]
    chat.env.woop.accounts[:] = [a for a in chat.env.woop.accounts if a["id"] != "acct2"]
    assert "isn't connected" in chat.press(plan).json()["detail"]
    assert not chat.posted()
    # One connected when planned, two at the press: the one the card named.
    plan = chat.say("post it", BOTH, "Planned.")["plan"]
    assert plan["accounts"] == {"youtube": "acct1", "tiktok": "acct3"}
    chat.env.woop.add_account("YOUTUBE", "new one")["id"] = "acct9"
    assert chat.press(plan).status_code == 200 and chat.posted() == [["acct1", "acct3"]]


def test_the_line_says_what_else_the_reply_did(chat):
    out = chat.say("Call it Big Win and post it", ("set_clip_text", {"clip_id": chat.clip, "title": "Big Win"}),
                   BOTH, "Renamed, and it goes to channel1.")
    assert out["plan_line"]["before"] and out["reply"] == f"{out['plan_line']['before']}\n\n{PLAN_LINE}"


# ---- a change to the plan ---------------------------------------------------


def test_the_model_is_given_the_last_plan_without_its_channel(chat):
    out = chat.say("post it", {**BOTH, "accounts": {"youtube": "channel2"}, "every_hours": 3}, "Planned.")
    note = out["plan_note"]
    assert f'"clip_ids": [{chat.clip}]' in note and '"every_hours": 3' in note and "vid1" in note
    assert "Clip hook 0" in note and "channel2" not in note and "acct2" not in note
    turn = {"role": "assistant", "content": "x", "steps": [{"tool": "schedule_clips_plan", "ok": True}], "plan": note}
    assert note in history_line([turn])
    # Posted or dropped since: the last reply is another one.
    assert "plan card" not in history_line([turn, {"role": "assistant", "content": "Scheduled 1 clip.", "steps": []}])
    assert "plan card" not in history_line([{**turn, "plan": None}])


# ---- other apps, with no card -----------------------------------------------


def test_over_mcp_an_open_channel_is_refused_with_the_list(chat):
    args = {"clip_ids": [chat.clip], **BOTH}
    for tool in (mcp._schedule_clips_plan, mcp._schedule_clips_execute):
        with pytest.raises(urllib.error.HTTPError) as e:
            tool(args)
        told = json.loads(e.value.read())["detail"]
        assert "YouTube: @channel1, @channel2" in told and '{"youtube": "all"}' in told and "TikTok" not in told
    assert not chat.posted()
    assert "youtube (channel1, @channel2)" in mcp._schedule_clips_plan({**args, "accounts": {"youtube": "all"}})
    woop.save_settings(chat.env.db, {"accounts": {"youtube": "acct2"}})
    mcp._schedule_clips_execute({**args, "accounts": {"youtube": "all"}})
    assert chat.posted() == [["acct1", "acct2", "acct3"]]
    # The Publish window's own choice for next time is left alone.
    assert woop.load_settings(chat.env.db)["accounts"] == {"youtube": "acct2"}


def test_over_mcp_publish_when_done_needs_the_channel_too(chat, monkeypatch):
    real, jobs = mcp._request, []
    monkeypatch.setattr(mcp, "_request", lambda m, p, b=None, **k: (
        jobs.append(b) or {"job_id": 1}) if p == "/jobs" else real(m, p, b))
    ask = {"url": "u", "publish_when_done": ["youtube"]}
    assert "@channel1, @channel2" in mcp._queue_video(ask) and not jobs
    with monkeypatch.context() as m:
        _unreadable(m)
        assert "could not be read" in mcp._queue_video(ask) and not jobs
    mcp._queue_video({**ask, "accounts": {"youtube": "all"}})
    mcp._queue_video({**ask, "accounts": {"youtube": "channel2"}})
    mcp._queue_video({**ask, "publish_when_done": ["tiktok"]})
    assert [j["then"].get("accounts") for j in jobs] == [None, {"youtube": ["channel2"]}, None]
    chat.env.woop.accounts[:] = chat.env.woop.accounts[1:]
    mcp._queue_video(ask)
    assert len(jobs) == 4


def test_the_publish_window_still_posts_to_all_without_a_choice(chat):
    r = chat.client.post("/woopsocial/batch", json={"clip_ids": [chat.clip], "platforms": ["youtube"]})
    assert r.status_code == 200 and chat.posted() == [["acct1", "acct2"]]


def test_the_direct_youtube_card_says_where_it_goes(chat, monkeypatch):
    from core import secrets

    monkeypatch.setattr(secrets, "has", lambda *a: True)
    yt.save_settings(chat.env.db, {"enabled": True})
    yt.save_accounts(chat.env.db, [{"id": "a", "title": "Main Show", "default": True}])
    plan = ("publish_plan", {"clip_ids": [chat.clip]})
    line = "This goes to Main Show, your default YouTube channel."
    out = chat.say("upload it", plan, "Planned.")
    assert out["plan"]["items"] and line not in out["plan"]["warnings"] and out["reply"] == "Planned."
    yt.save_accounts(chat.env.db, [{"id": "a", "title": "Main Show", "default": True}, {"id": "b", "title": "Other"}])
    assert line in chat.say("upload it", plan, "Planned.")["plan"]["warnings"]
    refused = chat.say("upload it to Other", ("publish_plan", {"clip_ids": [chat.clip], "channel": "Other"}), "No.")
    assert refused["plan"] is None and "can't take a channel" in refused["steps"][0]["result"]


# ---- the card in the window -------------------------------------------------


def _schedule(ch1, ch2, **extra):
    return {"platforms": ["youtube", "tiktok"], "accounts": {"tiktok": "t"}, "account_labels": {"tiktok": "tiktoker"},
            "channels": {"youtube": [{"id": "a1", "name": "channel1", "ticked": ch1},
                                     {"id": "a2", "name": "@channel2", "ticked": ch2}]}, **extra}


def test_the_ticks_decide_the_button_and_what_it_sends(tmp_path):
    out = _run(tmp_path, """
      const one = m.tickChannel(data, 'youtube', 'a2', true), both = m.tickChannel(one, 'youtube', 'a1', true);
      const none = m.tickChannel(one, 'youtube', 'a2', false);
      return [data, one, both, none].map(s => [m.openPlatforms(s), m.planAccounts(s).youtube, m.planNames(s, 'youtube'),
        m.planNames(s, 'tiktok')]).concat([m.openPlatforms(null)])""", _schedule(False, False))
    assert out == [[["youtube"], [], "", "@tiktoker"], [[], "a2", "@channel2", "@tiktoker"],
                   [[], ["a1", "a2"], "@channel1, @channel2", "@tiktoker"], [["youtube"], [], "", "@tiktoker"], []]


def test_after_a_refused_press_the_boxes_follow_what_is_connected(tmp_path):
    def rows(*names):
        return [{"id": i, "platform": p, "username": i} for p, i in names]

    yt1, yt2, yt3 = ("youtube", "a1"), ("youtube", "a2"), ("youtube", "a3")
    tt = ("tiktok", "t")
    cases = [[_schedule(True, True), rows(yt1, yt2, yt3, tt)],             # only busy: the ticks stay, a new one is off
             [_schedule(True, True), rows(yt1, tt)],                        # a ticked one is gone: pick again
             [_schedule(True, False), rows(tt)],                            # all gone: the send keeps saying so
             [{**_schedule(False, False), "channels": {}}, rows(yt1, yt2, tt)],   # could not be read when planned
             [{**_schedule(False, False), "channels": {}}, rows(yt1, tt)],        # one, but none kept: ticked first
             [{**_schedule(False, False), "channels": {}, "accounts": {"youtube": "a1", "tiktok": "t"}},
              rows(yt1, yt2, tt)]]                                           # the one kept stays, unticked if new
    out = _run(tmp_path, """
      return data.map(([s, rows]) => { const f = m.freshChannels(s, rows);
        return [Object.entries(f.channels).map(([p, g]) => [p, g.map(c => c.id + (c.ticked ? '+' : ''))]),
                f.accounts.tiktok]})""", cases)
    assert out == [[[["youtube", ["a1+", "a2+", "a3"]]], "t"], [[["youtube", ["a1"]]], "t"],
                   [[["youtube", ["a1+", "a2"]]], "t"], [[["youtube", ["a1", "a2"]]], "t"],
                   [[["youtube", ["a1"]]], "t"], [[["youtube", ["a1+", "a2"]]], "t"]]


def test_the_card_shows_boxes_and_waits_for_a_tick():
    src = (UI / "components" / "Assistant.tsx").read_text(encoding="utf-8")
    button = src[:src.index("onClick={confirmPlan}")][-260:]
    assert "disabled={busy || unpicked.length > 0}" in button and "t('Pick a channel first.')" in button
    assert "{t('Post to')} ({platformLabel(platform)})" in src and 'type="checkbox"' in src
    assert "t('Which {platform} channel?')" in src
    sent = src[src.index("api.woopSocialBatch({"):]
    sent = sent[:sent.index("})")]
    assert "accounts: planAccounts(schedule)" in sent and "channel_rule: 'card'" in sent


def test_the_window_writes_the_plans_line_and_sends_the_last_plan_back(tmp_path):
    out = _run(tmp_path, """
      const h = m.historyFor([{role: 'assistant', text: 'a', steps: [], planNote: 'the plan'}, {role: 'assistant', text: 'b', steps: []}]);
      return [m.planLine('', s => s), m.planLine('Renamed.', s => s), h.map(x => x.plan ?? null)]""")
    assert out == [PLAN_LINE, f"Renamed.\n\n{PLAN_LINE}", ["the plan", None]]
    src = (UI / "components" / "Assistant.tsx").read_text(encoding="utf-8")
    assert "planNote: res.plan_note" in src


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
    r = chat.client.post("/publish/sync", json={})
    assert r.status_code == 404
    assert r.json()["detail"] == "No posting service is switched on. Turn one on in Settings."


def test_the_window_says_one_clip_once(tmp_path):
    out = _run(tmp_path, """
      const name = (id) => `"Clip ${id}"`; const tr = (s) => s;
      return [m.scheduledWords({started: [{clip_id: 1}], skipped: [{clip_id: 1, reason: 'waiting on YouTube.'}]}, name, tr),
              m.scheduledWords({started: [{clip_id: 1}, {clip_id: 2}], skipped: [{clip_id: 3, reason: 'no file.'}]}, name, tr)]""")
    assert out == ['Scheduled 1 clip. Not on every platform, "Clip 1": waiting on YouTube.',
                   'Scheduled 2 clips. Skipped "Clip 3": no file.']
    clips = (UI / "pages" / "ClipStudio.tsx").read_text(encoding="utf-8")
    assert "publishSetup.schedule && (" in clips
