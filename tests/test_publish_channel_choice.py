"""A channel somebody chose never turns into every channel, on each way to
publish: AI Chat's plan and its button, MCP, the single Publish, Upload-Post
profiles, watched channels, a job's own publish and retries.

Against stand-ins of WoopSocial and Upload-Post on 127.0.0.1. Fake keys only.
"""

import io
import json
import shutil
import subprocess
import urllib.error
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fakes.publish_env import close_env, make_env
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.state import StateDB
from publish import woopsocial as ws
from publish.errors import NotConnected, RateLimited
from server import mcp, publish_api, publish_retry, uploadpost_api, woopsocial_api, woopsocial_space
from server import uploadpost_service as up
from server import woopsocial_service as woop

UI = Path(__file__).resolve().parent.parent / "ui" / "src" / "renderer" / "src"


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch, youtube_accounts=2, profiles=("clips-kitty", "second"))
    yield e
    close_env(e)


@pytest.fixture
def client(tmp_path, env, monkeypatch):
    app = FastAPI()
    opener = lambda: StateDB(tmp_path / "state.db")   # noqa: E731
    woopsocial_api.install(app, config={}, db=opener, data_dir=env.data_dir)
    uploadpost_api.install(app, config={}, db=opener, data_dir=env.data_dir)
    publish_api.install(app, db=opener, data_dir=env.data_dir)
    c = TestClient(app, base_url="http://127.0.0.1")

    def request(method, path, body=None, timeout=None):
        r = c.request(method, path, json=body)
        if r.status_code >= 400:
            raise urllib.error.HTTPError(path, r.status_code, "refused", {}, io.BytesIO(r.content))
        return r.json()

    monkeypatch.setattr(mcp, "_request", request)
    return c


def _accounts_posted_to(env):
    return [sorted(k["socialAccountId"] for k in p["socialAccountPosts"]) for p in env.woop.posts.values()]


def _unreadable(monkeypatch):
    def down(self, *a, **k):
        raise RateLimited("WoopSocial is busy.")

    monkeypatch.setattr(ws.WoopSocialClient, "social_accounts", down)


def _press(client, plan):
    """What the card's button sends (Assistant.tsx confirmPlan)."""
    return client.post("/woopsocial/batch", json={
        "clip_ids": [i["clip_id"] for i in plan["items"]], "platforms": plan["platforms"],
        "per_day": plan["per_day"], "gap_hours": plan["gap_hours"],
        **({"accounts": plan["accounts"]} if plan["accounts"] else {})})


def test_a_plan_made_while_the_accounts_cannot_be_read_keeps_the_channel(client, env, monkeypatch):
    ids = [env.clip(0), env.clip(1)]
    body = {"clip_ids": ids, "platforms": ["youtube"], "per_day": 5, "accounts": {"youtube": "channel2"}}
    with monkeypatch.context() as m:
        _unreadable(m)
        plan = client.post("/woopsocial/batch/plan", json=body).json()
        assert plan["accounts"] == {"youtube": "channel2"}
        assert plan["account_labels"] == {"youtube": "channel2"}
        assert "checked again before anything is posted" in plan["warnings"][0]
        # Still unreadable when the button is pressed: nothing, said plainly.
        r = _press(client, plan)
        assert r.status_code == 400 and "so nothing was posted. Try again in a moment." in r.json()["detail"]
        assert not env.woop.posts and not env.woop.requests("POST", "/media")
    assert len(_press(client, plan).json()["started"]) == 2
    assert _accounts_posted_to(env) == [["acct2"], ["acct2"]]


def test_a_channel_disconnected_after_the_plan_posts_nowhere(client, env):
    cid = env.clip(0)
    plan = client.post("/woopsocial/batch/plan", json={"clip_ids": [cid], "per_day": 5,
                                                       "accounts": "channel2"}).json()
    assert plan["accounts"] == {"youtube": "acct2"}
    env.woop.accounts[:] = [a for a in env.woop.accounts if a["id"] != "acct2"]
    r = _press(client, plan)
    assert r.status_code == 400
    assert "isn't connected to WoopSocial, so nothing was posted. Connected now: @channel1." in r.json()["detail"]
    assert not env.woop.posts


@pytest.mark.parametrize("extra", [
    {"accounts": ["channel2"]}, {"accounts": "channel2"}, {"accounts": "@Channel2"},
    {"accounts": {"YouTube": "channel2"}}, {"accounts": [{"platform": "YouTube", "username": "channel2"}]},
    {"channel": "channel2"}, {"account": {"youtube": ["channel2"]}},
    {"platforms": ["YouTube"], "accounts": "channel2"}, {"platforms": "YouTube", "accounts": ["@channel2"]},
])
def test_every_form_a_model_sends_posts_to_that_channel_only(client, env, extra):
    cid = env.clip(0)
    args = {"clip_ids": [cid], "per_day": 5, **extra}
    text = mcp._schedule_clips_plan(args)
    assert "youtube (channel2)" in text and "not connected" not in text
    plan = client.post("/woopsocial/batch/plan", json=mcp.schedule_body(args, [cid])).json()
    assert plan["platforms"] == ["youtube"] and plan["account_labels"] == {"youtube": "channel2"}
    assert len(_press(client, plan).json()["started"]) == 1
    assert _accounts_posted_to(env) == [["acct2"]]


@pytest.mark.parametrize("extra", [
    {"accounts": {"youtube": True}}, {"accounts": {"main": "channel2"}}, {"accounts": "{oops"},
    {"account": "channel1", "channel": "channel2"}, {"platforms": ["youtube:channel2"]},
    {"platforms": ["youtube"], "accounts": {"tiktok": "tiktoker"}},
])
def test_what_a_model_sends_that_cannot_be_read_is_refused(client, env, extra):
    cid = env.clip(0)
    for tool in (mcp._schedule_clips_plan, mcp._schedule_clips_execute):
        assert tool({"clip_ids": [cid], **extra}).startswith("That was refused: ")
    assert not env.woop.posts


def test_an_unknown_channel_is_refused_by_the_plan(client, env):
    cid = env.clip(0)
    with pytest.raises(urllib.error.HTTPError) as e:
        mcp._schedule_clips_plan({"clip_ids": [cid], "accounts": ["nobody"]})
    assert "@channel1, @channel2" in json.loads(e.value.read())["detail"]


def test_with_no_choice_the_card_names_every_channel_it_posts_to(client, env):
    plan = client.post("/woopsocial/batch/plan", json={"clip_ids": [env.clip(0)],
                                                       "platforms": ["YouTube", "TikTok"]}).json()
    # The exact ids connected now, also with no choice: a channel connected
    # later never gets these posts.
    assert plan["accounts"] == {"youtube": ["acct1", "acct2"], "tiktok": "acct3"} and plan["warnings"] == []
    assert plan["account_labels"] == {"youtube": "channel1, @channel2", "tiktok": "tiktoker"}


def test_the_single_publish_takes_the_same_forms_and_refuses_the_same(client, env, monkeypatch):
    cid = env.clip(0)

    def send(accounts):
        return client.post(f"/woopsocial/clips/{cid}/publish",
                           json={"platforms": ["YouTube"], "title": "T", "accounts": accounts})

    for bad in ({"main": "channel2"}, ["nobody"]):
        assert send(bad).status_code == 400
    with monkeypatch.context() as m:
        _unreadable(m)
        assert "nothing was posted" in send(["channel2"]).json()["detail"]
    assert not env.woop.posts
    assert env.row(cid) is None
    assert send(["channel2"]).status_code == 200
    assert _accounts_posted_to(env) == [["acct2"]]


def test_several_channels_are_kept_and_the_windows_own_choice_stays(client, env):
    env.woop.add_account("YOUTUBE", "channel3")
    woop.save_settings(env.db, {"accounts": {"youtube": "acct2", "tiktok": "acct3"}})
    cid = env.clip(0)
    r = client.post("/woopsocial/batch", json={"clip_ids": [cid], "platforms": ["youtube"],
                                               "accounts": ["channel1", "channel3"]})
    assert len(r.json()["started"]) == 1
    assert _accounts_posted_to(env) == [["acct1", "acct4"]]
    assert json.loads(env.row(cid)["send_spec"])["accounts"] == ["acct1", "acct4"]
    assert woop.load_settings(env.db)["accounts"] == {"youtube": "acct2", "tiktok": "acct3"}


def test_a_watched_channels_choice_in_any_form_is_kept_or_refused(env):
    first, second = env.clip(0), env.clip(1)
    env.publish([first], once=True, remember=False, accounts={"YouTube": "channel2"})
    assert _accounts_posted_to(env) == [["acct2"]]
    with pytest.raises(NotConnected):
        env.publish([second], once=True, remember=False, accounts={"main": "channel2"})
    out = env.publish([second], once=True, remember=False, accounts={"youtube": "gone"})
    assert not out["started"] and len(env.woop.posts) == 1


def test_a_watch_moved_to_another_channel_never_resends_to_the_old_one(env):
    env.woop.add_account("YOUTUBE", "channel3")
    cid = env.clip(0)
    env.publish([cid], once=True, remember=False, accounts={"youtube": ["acct1", "acct2"]})
    post = next(iter(env.woop.posts))
    env.woop.set_status(post, "FAILED", account_id="acct1")
    env.woop.set_status(post, "PUBLISHED", account_id="acct2")
    env.db.record_clip_publish(cid, "youtube", {"state": "failed", "retry_at": ""})
    # Now only channel2, where it went out: nothing to send.
    env.publish([cid], once=True, remember=False, accounts={"youtube": "acct2"})
    assert len(env.woop.posts) == 1
    env.publish([cid], once=True, remember=False, accounts={"youtube": "acct4"})
    assert _accounts_posted_to(env)[1:] == [["acct4"]]


def test_a_retry_goes_to_the_chosen_channel_or_nowhere(env):
    cid = env.clip(0)
    env.woop.fill(0)
    env.publish([cid], accounts={"youtube": "acct2"})
    assert env.row(cid)["state"] == "waiting_space"
    env.woop.fill(10**9)
    good = env.row(cid)["send_spec"]
    env.db.record_clip_publish(cid, "youtube", {"send_spec": "{broken"})
    got = publish_retry.retry_clip(env.db, env.data_dir, cid)
    assert not got[0]["sent"] and "which channel" in got[0]["reason"] and not env.woop.posts
    env.db.record_clip_publish(cid, "youtube", {"send_spec": good})
    assert publish_retry.retry_clip(env.db, env.data_dir, cid)[0]["sent"]
    assert _accounts_posted_to(env) == [["acct2"]]


def test_a_jobs_own_publish_keeps_the_channel(env, tmp_path, capsys):
    from server.jobs import Worker

    env.clip(0)
    runner = type("R", (), {"config": {"paths": {"data_dir": str(env.data_dir)}}})()
    job = {"video_id": "vid1"}
    Worker._run_follow_up(runner, env.db, job, {"then": {
        "action": "publish", "platforms": ["youtube"], "accounts": {"main": "channel2"}}})
    assert not env.woop.posts and "could not be understood" in capsys.readouterr().out
    Worker._run_follow_up(runner, env.db, job, {"then": {
        "action": "publish", "platforms": ["YouTube"], "accounts": ["channel2"]}})
    assert _accounts_posted_to(env) == [["acct2"]]


def test_queue_video_passes_the_channel_on(monkeypatch):
    sent = []
    monkeypatch.setattr(mcp, "_request", lambda m, p, b=None, **k: sent.append(b) or {"job_id": 1})
    mcp._queue_video({"url": "u", "publish_when_done": "YouTube", "channel": "channel2", "watermark_profile_id": 3})
    assert sent[0]["then"] == {"action": "publish", "platforms": ["youtube"], "accounts": {"youtube": "channel2"}}
    assert "nothing was queued" in mcp._queue_video({"url": "u", "publish_when_done": ["youtube"],
                                                     "accounts": {"main": "x"}})
    assert len(sent) == 1


def test_an_upload_post_profile_in_any_form(client, env):
    cid = env.clip(0)
    base = {"clip_id": cid, "platforms": ["TikTok"], "title": "T"}
    assert "nothing was posted" in mcp._uploadpost_publish({**base, "profile": ["clips-kitty", "second"]})
    with pytest.raises(urllib.error.HTTPError) as e:
        mcp._uploadpost_publish({**base, "account": "nobody"})
    assert "Profiles there: clips-kitty, second." in json.loads(e.value.read())["detail"]
    assert env.row(cid, "tiktok") is None
    assert mcp._uploadpost_publish({**base, "profile": ["@Second"]}).startswith("Started.")
    assert env.row(cid, "tiktok")["account_id"] == "second"


def test_the_direct_youtube_plan_says_it_cannot_take_a_channel(monkeypatch):
    monkeypatch.setattr(mcp, "_request", lambda *a, **k: pytest.fail("nothing is planned"))
    assert "default YouTube channel" in mcp._publish_plan({"clip_ids": [1], "channel": "channel2"})


# ---- Try again with the service switched off, and counting clips -----------


def test_try_again_on_a_switched_off_service_says_so(client, env):
    cid = env.clip(0)
    env.publish([cid])
    env.db.record_clip_publish(cid, "youtube", {"state": "failed"})
    before = len(env.woop.requests())
    woop.save_settings(env.db, {"enabled": False})
    for upload_post_on in (True, False):
        up.save_settings(env.db, {"enabled": upload_post_on})
        r = client.post("/publish/retry", json={"clip_id": cid, "platforms": ["youtube"]})
        assert r.status_code == 400
        assert r.json()["detail"] == ("WoopSocial is switched off, so this was not sent. "
                                      "Turn it on in Settings, then press Try again.")
    assert len(env.woop.requests()) == before
    up.save_settings(env.db, {"enabled": True})
    assert client.post("/publish/retry", json={"clip_id": 999}).json()["detail"] == "Nothing failed on that clip."


def test_free_up_space_counts_clips_and_names_each_once(client, env, monkeypatch):
    said = []
    monkeypatch.setattr(woopsocial_space, "_activity_sink", said.append)
    first, second = env.clip(0), env.clip(1)
    for cid in (first, second, first):
        # Changed since, so the second post of it needs its own copy.
        path = Path(env.db.get_clip(cid)["path"])
        path.write_bytes(path.read_bytes() + b"x")
        env.publish([cid])
        for post in env.woop.posts:
            env.woop.set_status(post, "PUBLISHED")
        env.db.record_clip_publish(cid, "youtube", {"state": "published"})
    dry = client.post("/woopsocial/space/free", json={"dry_run": True}).json()
    assert (dry["count"], dry["clips"]) == (3, 2)
    client.post("/woopsocial/space/free", json={"dry_run": False})
    assert "removed the copies of 2 posted clips" in said[0] and said[0].count("Clip hook 0") == 1
    recent = client.get("/woopsocial/space").json()["recently_freed"]
    assert sorted(r["clip_id"] for r in recent) == sorted([first, second])


# ---- the windows -------------------------------------------------------------


def test_a_kept_channel_that_is_gone_is_not_read_as_all(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    src = (UI / "lib" / "woopTargets.ts").read_text(encoding="utf-8")
    module = tmp_path / "w.ts"
    module.write_text(src.replace("import { platformLabel } from './uploadpost'", "const platformLabel = (p: string) => p"),
                      encoding="utf-8")
    script = (f"const m = await import({json.dumps(module.as_uri())});"
              "const a = [{id: 'acct2', platform: 'youtube', username: 'b'}];"
              "console.log(JSON.stringify([undefined, '', 'all', 'acct2', 'acct9'].map(k => m.pickedAccount('youtube', a, k))"
              ".concat(m.pickedAccount('tiktok', a, 'acct2'), m.pickedAccount('youtube', [], 'acct2'))))")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == ["all", "all", "all", "acct2", "gone", "gone", "gone"]


def test_the_windows_wait_for_the_choice_and_show_the_apps_own_words():
    dialog = (UI / "components" / "PublishAllDialog.tsx").read_text(encoding="utf-8")
    assert dialog.count("targets !== 'ok' || mustPick") == 2   # the button and run()
    card = (UI / "components" / "Assistant.tsx").read_text(encoding="utf-8")
    assert "setPlanNote(t(errorText(e)))" in card
    assert "plan.length === 1 ? 'clip ready to post to' : 'clips ready to post to'" in card
    schedule = (UI / "components" / "ScheduleView.tsx").read_text(encoding="utf-8")
    assert "errorText(e)" in schedule and "String(e)" not in schedule
    assert "count: dry.clips" in (UI / "components" / "WoopSocialSpace.tsx").read_text(encoding="utf-8")
