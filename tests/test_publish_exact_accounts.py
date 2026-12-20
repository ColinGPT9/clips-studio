"""Every post keeps the exact accounts it is for, from the moment it is made.

One channel connected, or "all" of them: the ids connected then. A channel
connected later never gets an older post, and one that is gone or swapped
gets nothing, said on the row. Every way: AI Chat's card, the Publish window,
the single Publish, MCP, a job's publish when done, watched channels, Try
again, the automatic retry and waiting for room. Rows an older version made
(no accounts kept) still go out with one channel; with several, where their
first try went, else a person picks.

Against the WoopSocial stand-in on 127.0.0.1. Fake keys only.
"""

import io
import json
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fakes.publish_env import close_env, make_env
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_ui_assistant_chat import _run

from core.state import StateDB
from publish import targets
from publish import woopsocial as ws
from publish.errors import RateLimited
from server import automation, mcp, publish_api, publish_retry, woopsocial_api
from server import woopsocial_service as woop


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch, youtube_accounts=1)
    yield e
    close_env(e)


@pytest.fixture
def client(tmp_path, env, monkeypatch):
    app = FastAPI()
    opener = lambda: StateDB(tmp_path / "state.db")   # noqa: E731
    woopsocial_api.install(app, config={}, db=opener, data_dir=env.data_dir)
    publish_api.install(app, db=opener, data_dir=env.data_dir)
    c = TestClient(app, base_url="http://127.0.0.1")

    def request(method, path, body=None, timeout=None):
        r = c.request(method, path, json=body)
        if r.status_code >= 400:
            raise urllib.error.HTTPError(path, r.status_code, "refused", {}, io.BytesIO(r.content))
        return r.json()

    monkeypatch.setattr(mcp, "_request", request)
    return c


def _later(hours):
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def _kids(env):
    return [sorted(c["socialAccountId"] for c in p["socialAccountPosts"]) for p in env.woop.posts.values()]


def _second(env, name="channel2"):
    """Connect another YouTube channel on "the WoopSocial site"."""
    acct = env.woop.add_account("YOUTUBE", name)
    acct["id"] = f"new-{name}"
    return acct["id"]


def _spec(env, cid, platform="youtube"):
    return json.loads(env.row(cid, platform)["send_spec"])


def _retry_due(env):
    return publish_retry.run_due(env.db, env.data_dir, now=_later(7))


# ---- AI Chat's card, the Publish window, the single Publish -----------------------


@pytest.mark.parametrize("how", ["automatic", "try again"])
def test_a_card_post_that_waited_for_room_goes_to_its_one_channel_only(client, env, how):
    cid = env.clip(0, size=5000)
    plan = client.post("/woopsocial/batch/plan", json={
        "clip_ids": [cid], "platforms": ["youtube"], "per_day": 5, "channel_rule": "card"}).json()
    assert plan["accounts"] == {"youtube": "acct1"} and plan["account_labels"] == {"youtube": "channel1"}
    env.woop.fill(1000)
    r = client.post("/woopsocial/batch", json={"clip_ids": [cid], "platforms": ["youtube"], "per_day": 5,
                                               "accounts": plan["accounts"], "channel_rule": "card"})
    assert r.status_code == 200 and env.row(cid)["state"] == "waiting_space"
    assert _spec(env, cid)["accounts"] == ["acct1"]
    _second(env)
    env.woop.fill(10**9)
    if how == "automatic":
        _retry_due(env)
    else:
        assert client.post("/publish/retry", json={"clip_id": cid}).json()["results"][0]["sent"]
    assert _kids(env) == [["acct1"]]


def test_the_publish_window_keeps_the_one_channel_it_showed(client, env):
    shown, old_client = env.clip(0, size=5000), env.clip(1, size=5000)
    env.woop.fill(1000)
    # As the window sends it now (the only account's id), and as an older
    # caller sends it (no accounts at all): both keep acct1.
    client.post("/woopsocial/batch", json={"clip_ids": [shown], "platforms": ["youtube"],
                                           "accounts": {"youtube": "acct1"}})
    client.post("/woopsocial/batch", json={"clip_ids": [old_client], "platforms": ["youtube"]})
    assert _spec(env, shown)["accounts"] == _spec(env, old_client)["accounts"] == ["acct1"]
    _second(env)
    env.woop.fill(10**9)
    _retry_due(env)
    assert _kids(env) == [["acct1"], ["acct1"]]
    # One account: nothing to offer next time, so a second one isn't preset.
    assert woop.load_settings(env.db)["accounts"] == {}


def test_the_publish_windows_all_is_the_channels_it_showed(client, env):
    new = _second(env)
    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    client.post("/woopsocial/batch", json={"clip_ids": [cid], "platforms": ["youtube"],
                                           "accounts": {"youtube": ["acct1", new]}})
    _second(env, "channel3")
    env.woop.fill(10**9)
    _retry_due(env)
    assert _kids(env) == [sorted(["acct1", new])]


def test_the_single_publish_keeps_its_one_channel_through_a_failed_send(client, env, monkeypatch):
    cid = env.clip(0)
    real = ws.WoopSocialClient.upload_media
    calls = []

    def busy_once(self, *a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise RateLimited("WoopSocial is busy.")
        return real(self, *a, **k)

    monkeypatch.setattr(ws.WoopSocialClient, "upload_media", busy_once)
    r = client.post(f"/woopsocial/clips/{cid}/publish", json={"platforms": ["youtube", "tiktok"], "title": "T"})
    assert r.status_code == 200 and r.json()["waiting"]
    assert _spec(env, cid)["accounts"] == ["acct1"] and _spec(env, cid, "tiktok")["accounts"] == ["acct2"]
    _second(env)
    _retry_due(env)
    # Still only the channel there was.
    assert sorted(a for kids in _kids(env) for a in kids) == ["acct1", "acct2"]


def test_a_platform_with_nothing_connected_never_gets_a_channel_connected_later(client, env):
    env.woop.accounts[:] = [a for a in env.woop.accounts if a["platform"] != "TIKTOK"]
    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    client.post("/woopsocial/batch", json={"clip_ids": [cid], "platforms": ["youtube", "tiktok"]})
    assert env.row(cid)["state"] == "waiting_space" and env.row(cid, "tiktok") is None
    env.woop.add_account("TIKTOK", "tiktoker")["id"] = "late-tiktok"
    env.woop.fill(10**9)
    _retry_due(env)
    assert _kids(env) == [["acct1"]]


# ---- gone or swapped ----------------------------------------------------------------


def test_a_swapped_channel_gets_nothing_and_try_again_offers_the_pick(client, env):
    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    client.post("/woopsocial/batch", json={"clip_ids": [cid], "platforms": ["youtube"]})
    env.woop.accounts[:] = [a for a in env.woop.accounts if a["id"] != "acct1"]
    new = _second(env, "other")
    env.woop.fill(10**9)
    _retry_due(env)
    row = env.row(cid)
    assert not env.woop.posts and row["state"] == "failed" and row["error_kind"] == "needs_person"
    assert "isn't connected to WoopSocial" in row["error"] and "pick the channel" in row["error"]
    assert not row["retry_at"]
    got = client.post("/publish/retry", json={"clip_id": cid}).json()["results"][0]
    assert not got["sent"] and got["choose"] == [{"id": new, "name": "other"}] and not env.woop.posts
    bad = client.post("/publish/retry", json={"clip_id": cid, "accounts": {"youtube": "acct1"}}).json()
    assert not bad["results"][0]["sent"] and not env.woop.posts
    sent = client.post("/publish/retry", json={"clip_id": cid, "accounts": {"youtube": new}}).json()
    assert sent["results"][0]["sent"] and _kids(env) == [[new]]


def test_a_background_send_whose_channel_is_gone_still_sends_the_other_platforms(env):
    cid = env.clip(0)
    env.woop.accounts[:] = [a for a in env.woop.accounts if a["id"] != "acct1"]
    _second(env)
    out = env.publish([cid], ["youtube", "tiktok"], once=True, remember=False,
                      accounts={"youtube": "acct1", "tiktok": "acct2"})
    assert _kids(env) == [["acct2"]] and len(out["started"]) == 1
    row = env.row(cid)
    assert row["state"] == "failed" and row["error_kind"] == "needs_person" and not row["retry_at"]
    assert "isn't connected" in row["error"]


# ---- rows an older version made -------------------------------------------------------


def _old_row(env, cid, *, account_id=""):
    env.db.record_clip_publish(cid, "youtube", {
        "provider": "woopsocial", "state": "failed", "error": "busy", "error_kind": "transient",
        "retry_at": "2026-01-01T00:00:00Z", "request_id": "", "media_id": "", "account_id": account_id,
        "video_id": "vid1", "send_spec": json.dumps({"title": "T", "text": "words", "overrides": {},
                                                     "accounts": []})})


def test_an_older_row_with_one_channel_goes_out_as_before(env):
    cid = env.clip(0)
    _old_row(env, cid)
    _retry_due(env)
    assert _kids(env) == [["acct1"]]


def test_an_older_row_goes_where_its_first_try_went(env):
    cid = env.clip(0)
    _second(env)
    _old_row(env, cid, account_id="acct1")
    _retry_due(env)
    assert _kids(env) == [["acct1"]]


def test_an_older_row_with_several_channels_waits_for_a_pick(client, env):
    cid = env.clip(0)
    new = _second(env)
    _old_row(env, cid)
    _retry_due(env)
    row = env.row(cid)
    assert not env.woop.posts and row["error_kind"] == "needs_person" and not row["retry_at"]
    assert "Press Try again and pick the channel." in row["error"]
    got = client.post("/publish/retry", json={"clip_id": cid}).json()["results"][0]
    assert got["choose"] == [{"id": "acct1", "name": "channel1"}, {"id": new, "name": "channel2"}]
    assert client.post("/publish/retry", json={"clip_id": cid, "accounts": {"youtube": new}}).json()[
        "results"][0]["sent"]
    assert _kids(env) == [[new]]


# ---- MCP ------------------------------------------------------------------------------


def test_the_mcp_plan_names_the_exact_ids_and_the_execute_keeps_them(client, env):
    cid = env.clip(0)
    text = mcp._schedule_clips_plan({"clip_ids": [cid]})
    assert 'accounts {"youtube": "acct1"}' in text
    _second(env)
    # Without them, two channels are open now: refused with the list.
    with pytest.raises(urllib.error.HTTPError):
        mcp._schedule_clips_execute({"clip_ids": [cid]})
    assert mcp._schedule_clips_execute({"clip_ids": [cid], "accounts": {"youtube": "acct1"}}).startswith(
        "Scheduled 1")
    assert _kids(env) == [["acct1"]]


# ---- a job's publish when done --------------------------------------------------------


def _follow_up(env, then):
    from server.jobs import Worker

    runner = type("R", (), {"config": {"paths": {"data_dir": str(env.data_dir)}}})()
    Worker._run_follow_up(runner, env.db, {"video_id": "vid1"}, {"then": then})


def test_a_job_keeps_the_one_channel_there_was_when_it_was_queued(env):
    env.clip(0)
    then = woop.pin_then(env.db, env.data_dir, {"action": "publish", "platforms": ["youtube"]})
    assert then == {"action": "publish", "platforms": ["youtube"], "accounts": {"youtube": ["acct1"]},
                    "pinned": True}
    _second(env)
    _follow_up(env, json.loads(json.dumps(then)))
    assert _kids(env) == [["acct1"]]


def test_a_job_asked_for_all_keeps_the_channels_of_then(env):
    first = _second(env)
    env.clip(0)
    then = woop.pin_then(env.db, env.data_dir, {"action": "publish", "platforms": ["youtube"],
                                                "accounts": {"youtube": "all"}})
    assert then["accounts"] == {"youtube": ["acct1", first]}
    _second(env, "channel3")
    _follow_up(env, then)
    assert _kids(env) == [sorted(["acct1", first])]


def test_a_job_naming_a_channel_that_isnt_connected_is_refused_when_queued(env):
    with pytest.raises(targets.AccountChoiceError):
        woop.pin_then(env.db, env.data_dir, {"action": "publish", "platforms": ["youtube"],
                                             "channel": "nobody"})


def test_a_job_queued_while_woopsocial_was_off(env, capsys):
    cid = env.clip(0)
    woop.save_settings(env.db, {"enabled": False})
    then = woop.pin_then(env.db, env.data_dir, {"action": "publish", "platforms": ["youtube"]})
    assert then == {"action": "publish", "platforms": ["youtube"]}
    woop.save_settings(env.db, {"enabled": True})
    new = _second(env)
    # Several connected at the end and none named: not sent, said on the row.
    _follow_up(env, then)
    row = env.row(cid)
    assert not env.woop.posts and row["state"] == "failed" and row["error_kind"] == "needs_person"
    assert "pick the channel" in row["error"] and "refused" in capsys.readouterr().out
    assert publish_retry.retry_clip(env.db, env.data_dir, cid, accounts={"youtube": new})[0]["sent"]
    assert _kids(env) == [[new]]


def test_a_job_queued_while_woopsocial_was_off_with_one_channel_at_the_end(env):
    env.clip(0)
    _follow_up(env, {"action": "publish", "platforms": ["youtube"]})
    assert _kids(env) == [["acct1"]]


# ---- watched channels -----------------------------------------------------------------


def _rows(*pairs):
    return [{"id": i, "platform": p, "username": i} for p, i in pairs]


def test_a_watch_is_saved_with_the_exact_ids():
    settings = automation.PublishSettings(platforms=["youtube", "tiktok"], accounts={"youtube": ""})
    rows = _rows(("youtube", "a1"), ("youtube", "a2"), ("tiktok", "t"))
    assert automation.pin_watch_accounts(settings, rows).accounts == {"youtube": ["a1", "a2"], "tiktok": "t"}
    chosen = settings.model_copy(update={"accounts": {"youtube": "a2"}})
    assert automation.pin_watch_accounts(chosen, rows).accounts == {"youtube": "a2", "tiktok": "t"}
    # Couldn't be read: [] there, settled when it publishes.
    assert automation.pin_watch_accounts(settings, None).accounts == {"youtube": [], "tiktok": []}


def test_what_a_watch_publishes_to():
    rows = _rows(("youtube", "a1"), ("tiktok", "t"))
    send = automation.watch_accounts
    # An older version's "every account": the ones connected now, kept.
    old = automation.PublishSettings(platforms=["youtube", "tiktok"])
    assert send(old, rows) == ({"youtube": ["a1"], "tiktok": ["t"]}, {"youtube": "a1", "tiktok": "t"}, [])
    pinned = old.model_copy(update={"accounts": {"youtube": "a1", "tiktok": "t"}})
    later = rows + _rows(("youtube", "a2"))
    assert send(pinned, later) == ({"youtube": ["a1"], "tiktok": ["t"]}, None, [])
    # Couldn't be read when saved: the one connected, or a person chooses.
    unknown = old.model_copy(update={"accounts": {"youtube": [], "tiktok": "t"}})
    assert send(unknown, rows)[0] == {"youtube": ["a1"], "tiktok": ["t"]}
    with pytest.raises(automation.WatchChannelError, match="More than one YouTube channel"):
        send(unknown, later)
    # Gone: the rest still go, said; all gone, a person chooses.
    two = old.model_copy(update={"accounts": {"youtube": ["a1", "a2"], "tiktok": "t"}})
    out = send(two, rows)
    assert out[0] == {"youtube": ["a1"], "tiktok": ["t"]} and "isn't connected any more" in out[2][0]
    with pytest.raises(automation.WatchChannelError, match="isn't connected any more"):
        send(pinned, _rows(("youtube", "b1"), ("tiktok", "t")))


def test_a_watched_channel_never_posts_to_a_channel_connected_later(env, monkeypatch):
    cid = env.clip(0)
    watch_id = env.db.insert_watch("youtube", "UC1", name="A channel",
                                   publish=automation.PublishSettings(platforms=["youtube"]).model_dump_json())
    channels = automation.woopsocial_channels(env.data_dir)
    publisher = automation.woopsocial_publisher(env.data_dir)
    watcher = automation.ChannelWatcher(lambda: env.db, feed=None, worker=None, broadcaster=_Quiet(),
                                        publisher=publisher, channels=channels)
    monkeypatch.setattr(automation, "render_footer", lambda *a, **k: "")
    # An older version's watch: its accounts are kept as soon as they can be read.
    watcher._pin_old_watches(env.db, now=0)
    assert automation.publish_settings(env.db.get_watch(watch_id)).accounts == {"youtube": "acct1"}
    _second(env)
    watch = env.db.get_watch(watch_id)
    watcher._publish_now(env.db, {"url": "", "title": ""}, watch, automation.publish_settings(watch), [cid])
    assert _kids(env) == [["acct1"]]


class _Quiet:
    def publish(self, _event):
        pass


# ---- AI Chat after Cancel -------------------------------------------------------------


def test_after_cancel_the_dropped_plan_is_not_sent_with_the_next_message(tmp_path):
    out = _run(tmp_path, """
      const turns = [{role: 'user', text: 'post it'},
                     {role: 'assistant', text: 'Planned.', steps: [], planNote: 'schedule_clips_plan {}'}];
      return [m.historyFor(turns)[1].plan || null, m.historyFor(m.withoutPlanNotes(turns))[1].plan || null,
              m.withoutPlanNotes(turns)[1].text]""", None)
    assert out == ["schedule_clips_plan {}", None, "Planned."]


def test_a_name_without_its_platform_is_found_and_the_other_platform_keeps_its_one_account(client, env):
    new = _second(env)
    cid = env.clip(0)
    plan = client.post("/woopsocial/batch/plan", json={
        "clip_ids": [cid], "platforms": ["youtube", "tiktok"], "accounts": "channel2",
        "channel_rule": "named"}).json()
    assert plan["accounts"] == {"youtube": new, "tiktok": "acct2"}
