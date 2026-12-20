"""Publishing, as a second desktop test found it: a lost answer never posts
twice, the chosen channel and the per-clip switches are kept, a freed slot is
used again, and two presses at once send one post on one copy.

Against stand-ins of WoopSocial and Upload-Post on 127.0.0.1. Fake keys only.
Not tested on WoopSocial or Upload-Post.
"""

import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fakes.publish_env import close_env, make_env

from core.state import StateDB
from server import publish_retry, publish_sync, woopsocial_space
from server import uploadpost_service as up
from server import woopsocial_service as woop

TWO = ("youtube", "tiktok")
BUSY = (502, {"code": "BAD_GATEWAY", "message": "Bad gateway"})


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch)
    yield e
    close_env(e)


@pytest.fixture
def client(tmp_path, env):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from server import publish_api, uploadpost_api, woopsocial_api

    app = FastAPI()
    opener = lambda: StateDB(tmp_path / "state.db")   # noqa: E731
    woopsocial_api.install(app, config={}, db=opener, data_dir=env.data_dir)
    uploadpost_api.install(app, config={}, db=opener, data_dir=env.data_dir)
    publish_api.install(app, db=opener, data_dir=env.data_dir)
    return TestClient(app, base_url="http://127.0.0.1")


def _later(**kwargs):
    return datetime.now(timezone.utc) + timedelta(**kwargs)


def _at(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _entries(env):
    return Counter(c["platform"] for p in env.woop.posts.values() for c in p["socialAccountPosts"])


def _lose_the_answer(monkeypatch):
    """WoopSocial makes the post and its answer never arrives. Returns the undo."""
    from publish import woopsocial as ws

    real = ws.WoopSocialClient.create_post

    def made_then_lost(self, body):
        real(self, body)
        raise ws._classify(*BUSY, "")

    monkeypatch.setattr(ws.WoopSocialClient, "create_post", made_then_lost)
    return lambda: monkeypatch.setattr(ws.WoopSocialClient, "create_post", real)


# ---- a lost answer on a post to two platforms ------------------------------------


@pytest.mark.parametrize("order", [TWO, TWO[::-1]])
@pytest.mark.parametrize("how", ["worker", "person"])
def test_a_lost_answer_never_posts_twice(client, env, monkeypatch, how, order):
    cid = env.clip(0)
    back = _lose_the_answer(monkeypatch)
    env.publish([cid], platforms=TWO)
    back()
    if how == "worker":
        publish_retry.run_due(env.db, env.data_dir, now=_later(hours=1))
    else:
        first = client.post("/publish/retry", json={"clip_id": cid, "platforms": [order[0]]})
        assert first.status_code == 200
        # Both rows have the post already, so there is nothing left to send.
        assert client.post("/publish/retry", json={"clip_id": cid, "platforms": [order[1]]}).status_code == 400
    assert _entries(env) == {"YOUTUBE": 1, "TIKTOK": 1}
    (post_id,) = env.woop.posts
    for p in TWO:
        row = env.row(cid, p)
        assert (row["state"], row["request_id"], row["retry_at"]) == ("queued", post_id, "")


def test_a_copy_whose_answer_was_lost_is_freed_once_the_post_is_out(env, monkeypatch):
    cid = env.clip(0)
    back = _lose_the_answer(monkeypatch)
    env.publish([cid], platforms=TWO)
    back()
    publish_retry.run_due(env.db, env.data_dir, now=_later(hours=1))
    assert woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None)["count"] == 0
    env.woop.set_status(env.row(cid)["request_id"], "PUBLISHED")
    assert woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None)["count"] == 1


# ---- two presses at once ------------------------------------------------------------


def test_presses_at_the_same_moment_make_one_post_and_one_copy(tmp_path, env, monkeypatch):
    from publish import woopsocial as ws

    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    env.publish([cid], platforms=TWO)
    env.woop.fill(10**9)
    real = ws.WoopSocialClient.upload_media

    def slow(self, *args, **kwargs):
        time.sleep(0.3)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ws.WoopSocialClient, "upload_media", slow)
    start = threading.Barrier(4)
    failures = []

    def press(platform):
        db = StateDB(tmp_path / "state.db")
        try:
            start.wait(10)
            publish_retry.retry_clip(db, env.data_dir, cid, [platform])
        except Exception as e:
            failures.append(e)
        finally:
            db.close()

    threads = [threading.Thread(target=press, args=(p,)) for p in (*TWO, *TWO)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(60)
    assert failures == []
    assert _entries(env) == {"YOUTUBE": 1, "TIKTOK": 1}
    assert len(env.ledger()) == 1


def test_the_worker_leaves_a_clip_someone_is_sending(env):
    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    env.publish([cid])
    env.woop.fill(10**9)
    with publish_retry._one_at_a_time(cid, wait=True):
        (out,) = publish_retry.run_due(env.db, env.data_dir, now=_later(hours=1))
        assert out["sent"] is False
        assert env.row(cid)["retry_at"], "still due, for the next pass"
    assert publish_retry.run_due(env.db, env.data_dir, now=_later(hours=1))[0]["sent"]


# ---- a clip that waited for room stays one slot ----------------------------------------


def _waiting(env, scheduled_for):
    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    env.publish([cid], platforms=TWO, per_day=5)
    for p in TWO:
        env.db.record_clip_publish(cid, p, {"scheduled_for": scheduled_for})
    env.woop.fill(10**9)
    publish_retry.nudge_waiting(env.db)
    publish_retry.run_due(env.db, env.data_dir)
    times = {_at(p["schedule"]["scheduledFor"]) for p in env.woop.posts.values()}
    assert _entries(env) == {"YOUTUBE": 1, "TIKTOK": 1}
    return times


def test_a_slot_fourteen_minutes_away_is_kept(env):
    slot = _later(minutes=14).replace(microsecond=0)
    assert _waiting(env, slot.isoformat()) == {slot}


def test_past_its_slot_both_platforms_take_the_same_new_one(env):
    (when,) = _waiting(env, _later(hours=-3).isoformat(timespec="seconds"))
    assert when > _later()


# ---- a freed slot, through the services ------------------------------------------------


def _planned_earlier(env, clips):
    """As if the three posts were planned 40 seconds sooner, so a plan counted
    from now misses the gap between the first and the third by as much. The
    deleted one's own time is blanked: the gap alone must do."""
    for cid, seconds in ((clips[0], 40), (clips[2], 40)):
        was = _at(env.row(cid)["scheduled_for"])
        env.db.record_clip_publish(cid, "youtube", {
            "scheduled_for": (was - timedelta(seconds=seconds)).isoformat()})
    env.db.record_clip_publish(clips[1], "youtube", {"scheduled_for": ""})


def test_the_next_clip_takes_the_slot_of_a_post_deleted_on_woopsocial(env):
    clips = [env.clip(i) for i in range(4)]
    env.publish(clips[:3], per_day=3)
    old = [_at(env.row(c)["scheduled_for"]) for c in clips[:3]]
    env.woop.delete_post(env.row(clips[1])["request_id"])
    publish_sync.sync(env.db, env.data_dir)
    assert env.row(clips[1])["state"] == "removed"
    _planned_earlier(env, clips)
    env.publish([clips[3]], per_day=3)
    got = _at(env.row(clips[3])["scheduled_for"])
    assert old[0] < got < old[2]


def test_the_next_clip_takes_a_freed_slot_on_upload_post(client, env):
    clips = [env.clip(i) for i in range(4)]
    body = {"platforms": ["youtube"], "per_day": 5, "gap_hours": 1}
    client.post("/uploadpost/batch", json={**body, "clip_ids": clips[:3]})
    old = [_at(env.row(c)["scheduled_for"]) for c in clips[:3]]
    env.up.cancel(env.row(clips[1])["job_id"])
    client.post("/publish/sync", json={})
    _planned_earlier(env, clips)
    client.post("/uploadpost/batch", json={**body, "clip_ids": clips[3:]})
    assert old[0] < _at(env.row(clips[3])["scheduled_for"]) < old[2]


# ---- per-clip platform switches on Upload-Post --------------------------------------------


def test_upload_post_leaves_out_a_platform_switched_off_for_one_clip(client, env):
    a, b, c = (env.clip(i) for i in range(3))
    out = client.post("/uploadpost/batch", json={
        "clip_ids": [a, b, c], "platforms": list(TWO), "per_day": 5,
        "exclude": {str(a): ["tiktok"], str(c): list(TWO)}}).json()
    assert [s["clip_id"] for s in out["started"]] == [a, b]
    assert out["skipped"] == [{"clip_id": c, "reason": "excluded from every platform"}]
    assert {r["platform"] for r in env.db.clip_publishes(a)} == {"youtube"}
    assert {r["platform"] for r in env.db.clip_publishes(b)} == set(TWO)
    sent = [sorted(v for k, v in u["fields"] if k.startswith("platform")) for u in env.up.uploads]
    assert sent == [["youtube"], ["tiktok", "youtube"]]


# ---- a provider switched off with posts on their way -----------------------------------------


def test_the_schedule_still_hears_of_posts_on_a_provider_switched_off(client, env):
    cid = env.clip(0)
    env.publish([cid])
    env.woop.set_status(env.row(cid)["request_id"], "PUBLISHED")
    woop.save_settings(env.db, {"enabled": False})
    assert up.is_enabled(env.db)
    publish_sync.sync(env.db, env.data_dir)
    assert env.row(cid)["state"] != "published", "the background sync leaves it alone"
    assert client.post("/publish/sync", json={}).json()["published"] == 1
    assert env.row(cid)["state"] == "published"
