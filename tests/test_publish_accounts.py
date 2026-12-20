"""Choose which channel or profile a post goes to (#359).

Against stand-ins on 127.0.0.1, never the real services.
"""

import json

import pytest
from fakes.publish_env import close_env, make_env

from publish import woopsocial as ws
from publish.errors import NotConnected

pytest.importorskip("httpx")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.state import StateDB
from server import woopsocial_api
from server import woopsocial_service as woop


@pytest.fixture
def env2(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch, youtube_accounts=2)
    yield e
    close_env(e)


@pytest.fixture
def env1(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch, youtube_accounts=1)
    yield e
    close_env(e)


def _app(tmp_path, env):
    app = FastAPI()
    woopsocial_api.install(app, config={}, db=lambda: StateDB(tmp_path / "state.db"), data_dir=env.data_dir)
    return TestClient(app, base_url="http://127.0.0.1")


def _last_post_body(env):
    return list(env.woop.posts.values())[-1]


def test_a_chosen_account_is_the_only_one_posted_to(tmp_path, env2):
    c = _app(tmp_path, env2)
    cid = env2.clip(0)
    r = c.post(f"/woopsocial/clips/{cid}/publish",
               json={"platforms": ["youtube"], "title": "T", "accounts": {"youtube": "channel2"}})
    assert r.status_code == 200, r.text
    post = _last_post_body(env2)
    assert [ch["socialAccountId"] for ch in post["socialAccountPosts"]] == ["acct2"]
    assert env2.row(cid)["account_label"] == "channel2"
    assert woop.load_settings(env2.db)["accounts"] == {"youtube": "acct2"}


def test_no_choice_posts_to_every_account_as_one_row(env2):
    cid = env2.clip(0)
    env2.publish([cid], per_day=5)
    post = _last_post_body(env2)
    assert sorted(ch["socialAccountId"] for ch in post["socialAccountPosts"]) == ["acct1", "acct2"]
    rows = env2.db.clip_publishes(cid)
    assert len(rows) == 1 and rows[0]["account_label"] == "2 accounts"


def test_an_unknown_account_is_refused_before_any_upload(tmp_path, env2):
    c = _app(tmp_path, env2)
    cid = env2.clip(0)
    r = c.post(f"/woopsocial/clips/{cid}/publish",
               json={"platforms": ["youtube"], "title": "T", "accounts": {"youtube": "nobody"}})
    assert r.status_code == 400
    assert "nothing was posted. Connected now: @channel1, @channel2." in r.json()["detail"]
    assert not env2.woop.requests("POST", "/media")
    with pytest.raises(NotConnected):
        ws.pick_accounts([{"id": "a1", "platform": "YOUTUBE"}], {"youtube": "gone"})


def test_one_account_sends_the_same_body_as_before(env1):
    cid = env1.clip(0)
    env1.publish([cid], per_day=5)
    sent = _last_post_body(env1)
    expected = ws.build_post(
        media_id=sent["content"][0]["media"][0]["mediaId"], text=sent["content"][0]["text"],
        accounts=[a for a in env1.woop.accounts if a["platform"] == "YOUTUBE"],
        title=env1.db.get_clip(cid)["title"] or env1.db.get_clip(cid)["hook"],
        scheduled_for=sent["schedule"]["scheduledFor"],
    )
    got = {"content": sent["content"], "schedule": sent["schedule"],
           "socialAccounts": [{"platform": ch["platform"], "socialAccountId": ch["socialAccountId"]}
                              for ch in sent["socialAccountPosts"]]}
    want = {**expected, "socialAccounts": [{"platform": a["platform"], "socialAccountId": a["socialAccountId"]}
                                           for a in expected["socialAccounts"]]}
    assert json.dumps(got, sort_keys=True) == json.dumps(want, sort_keys=True)


def test_the_plan_names_the_account_and_the_batch_sends_there(tmp_path, env2):
    c = _app(tmp_path, env2)
    ids = [env2.clip(i) for i in range(2)]
    plan = c.post("/woopsocial/batch/plan", json={"clip_ids": ids, "platforms": ["youtube"],
                                                  "per_day": 5, "accounts": {"youtube": "channel2"}}).json()
    assert plan["account_labels"] == {"youtube": "channel2"}
    assert plan["accounts"] == {"youtube": "acct2"}
    r = c.post("/woopsocial/batch", json={"clip_ids": ids, "platforms": ["youtube"], "per_day": 5,
                                          "accounts": {"youtube": "channel2"}})
    assert len(r.json()["started"]) == 2
    for post in env2.woop.posts.values():
        assert [ch["socialAccountId"] for ch in post["socialAccountPosts"]] == ["acct2"]


def test_watch_accounts_reach_publish_clips(monkeypatch):
    from server import automation

    seen = {}

    def publisher(_d, **kwargs):
        seen.update(kwargs)
        return {"started": [], "skipped": []}

    runner = type("R", (), {"_publisher": staticmethod(publisher), "_channels": None,
                            "_accounts_for": automation.ChannelWatcher._accounts_for})()
    monkeypatch.setattr(automation, "render_footer", lambda *a, **k: "")
    settings = automation.PublishSettings(platforms=["youtube"], accounts={"youtube": "acct2"})
    automation.ChannelWatcher._publish_now(runner, None, {}, {}, settings, [1])
    assert seen["accounts"] == {"youtube": "acct2"}
    # No choice and no accounts to read (a publisher of its own): nothing
    # extra is passed, and publish_clips keeps the ones connected then.
    seen.clear()
    automation.ChannelWatcher._publish_now(runner, None, {}, {},
                                           automation.PublishSettings(platforms=["youtube"]), [1])
    assert "accounts" not in seen


def test_the_mcp_plan_shows_the_account_and_execute_passes_it(monkeypatch):
    from server import mcp

    calls = []

    def fake_request(method, path, body=None):
        calls.append((method, path, body))
        if path == "/woopsocial/batch/plan":
            return {"items": [{"clip_id": 1, "title": "A", "publish_at": "soon"}],
                    "platforms": ["youtube"], "per_day": 5, "gap_hours": 1,
                    "account_labels": {"youtube": "channel2"}}
        return {"started": [{"clip_id": 1}], "skipped": []}

    monkeypatch.setattr(mcp, "_request", fake_request)
    text = mcp._schedule_clips_plan({"clip_ids": [1], "accounts": {"youtube": "channel2"}})
    assert "youtube (channel2)" in text
    mcp._schedule_clips_execute({"clip_ids": [1], "accounts": {"youtube": "channel2"}})
    assert calls[-1][2]["accounts"] == {"youtube": "channel2"}
