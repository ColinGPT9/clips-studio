"""Publishing follow-ups: a second send never hides a post still waiting,
freeing space keeps another channel's failed post, a watched channel's
re-send goes only to the channel that failed, and sends that waited for room
keep to the daily plan.

Against stand-ins of WoopSocial and Upload-Post on 127.0.0.1, built from their
public docs. Fake keys only. Not tested on WoopSocial or Upload-Post.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fakes.publish_env import close_env, make_env

from core.state import StateDB
from server import posts, publish_retry, publish_sync, woopsocial_space


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch)
    yield e
    close_env(e)


@pytest.fixture
def env2(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch, youtube_accounts=2)
    yield e
    close_env(e)


def _client(tmp_path, e):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from server import publish_api, uploadpost_api, woopsocial_api

    app = FastAPI()
    opener = lambda: StateDB(tmp_path / "state.db")   # noqa: E731
    woopsocial_api.install(app, config={}, db=opener, data_dir=e.data_dir)
    uploadpost_api.install(app, config={}, db=opener, data_dir=e.data_dir)
    publish_api.install(app, db=opener, data_dir=e.data_dir)
    return TestClient(app, base_url="http://127.0.0.1")


def _later(days=2):
    return (datetime.now(timezone.utc) + timedelta(days=days)).replace(microsecond=0).isoformat()


def _at(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _children(e, account):
    return [(pid, c["deliveryStatus"]) for pid, p in e.woop.posts.items()
            for c in p["socialAccountPosts"] if c["socialAccountId"] == account]


def _schedule(c):
    return c.get("/publish/schedule").json()["posts"]


# ---- one row per clip and platform: a waiting post is never hidden ------------


def test_second_channel_while_first_still_scheduled_is_refused_not_hidden(tmp_path, env2):
    c = _client(tmp_path, env2)
    cid = env2.clip(0, size=20_000)
    first = c.post(f"/woopsocial/clips/{cid}/publish",
                   json={"platforms": ["youtube"], "title": "T", "scheduled_date": _later(2),
                         "accounts": {"youtube": "acct1"}})
    assert first.status_code == 200, first.text
    p1 = env2.row(cid)["request_id"]
    uploads = len(env2.woop.posts)

    second = c.post(f"/woopsocial/clips/{cid}/publish",
                    json={"platforms": ["youtube"], "title": "T", "scheduled_date": _later(3),
                          "accounts": {"youtube": "acct2"}})
    assert second.status_code == 400
    assert "already has a post waiting" in second.json()["detail"]
    assert "Post to" in second.json()["detail"]
    # Nothing was sent, and the first post is still the one the app follows.
    assert len(env2.woop.posts) == uploads
    assert env2.row(cid)["request_id"] == p1
    assert p1 in {p["request_id"] for p in _schedule(c)}

    # Once it has gone out, the clip can be posted there again (a repost).
    env2.woop.set_status(p1, "PUBLISHED")
    publish_sync.sync_woopsocial(env2.db, env2.data_dir)
    again = c.post(f"/woopsocial/clips/{cid}/publish",
                   json={"platforms": ["youtube"], "title": "T", "scheduled_date": _later(3),
                         "accounts": {"youtube": "acct2"}})
    assert again.status_code == 200, again.text
    assert env2.row(cid)["request_id"] != p1


def test_all_accounts_in_one_send_is_one_followed_post(tmp_path, env2):
    c = _client(tmp_path, env2)
    cid = env2.clip(0, size=20_000)
    r = c.post(f"/woopsocial/clips/{cid}/publish",
               json={"platforms": ["youtube"], "title": "T", "scheduled_date": _later(2)})
    assert r.status_code == 200, r.text
    assert set(env2.row(cid)["account_id"].split(",")) == {"acct1", "acct2"}


def test_batch_leaves_out_only_the_platform_still_waiting(env):
    cid = env.clip(0)
    env.publish([cid], platforms=("youtube",), start_at=_later(2))
    p1 = env.row(cid, "youtube")["request_id"]

    out = env.publish([cid], platforms=("youtube", "tiktok"), start_at=_later(3))
    assert [s["clip_id"] for s in out["started"]] == [cid]
    assert any("already has a post waiting" in s["reason"] and "YouTube" in s["reason"]
               for s in out["skipped"])
    assert env.row(cid, "youtube")["request_id"] == p1
    assert env.row(cid, "tiktok")["request_id"] not in ("", p1)


def test_failed_with_retry_due_counts_as_waiting(env):
    cid = env.clip(0)
    env.publish([cid], start_at=_later(2))
    env.db.record_clip_publish(cid, "youtube", {"state": "failed",
                                                "retry_at": "2030-01-01T00:00:00Z"})
    assert posts.still_waiting(env.db, cid, ["youtube"]) == {"youtube": "woopsocial"}
    env.db.record_clip_publish(cid, "youtube", {"retry_at": ""})
    assert posts.still_waiting(env.db, cid, ["youtube"]) == {}


def test_uploadpost_second_send_while_waiting_is_refused(tmp_path, env):
    c = _client(tmp_path, env)
    cid = env.clip(0)
    first = c.post(f"/uploadpost/clips/{cid}/publish",
                   json={"platforms": ["youtube"], "title": "T", "scheduled_date": _later(3)})
    assert first.status_code == 200, first.text
    r1 = env.row(cid)["request_id"]
    second = c.post(f"/uploadpost/clips/{cid}/publish",
                    json={"platforms": ["youtube"], "title": "T", "scheduled_date": _later(4)})
    assert second.status_code == 400
    assert "Upload-Post" in second.json()["detail"]
    assert len(env.up.uploads) == 1
    assert env.row(cid)["request_id"] == r1


# ---- Free up space keeps another channel's failed post -------------------------


def test_free_space_keeps_failed_post_reposted_only_on_another_channel(env2):
    cid = env2.clip(0, size=3000)
    env2.publish([cid], accounts={"youtube": "acct1"}, per_day=5)
    post_a = env2.row(cid)["request_id"]
    env2.woop.set_status(post_a, "FAILED", error="failed to send post to platform")
    publish_sync.sync_woopsocial(env2.db, env2.data_dir)
    # No automatic retry left: the person may post it elsewhere.
    env2.db.record_clip_publish(cid, "youtube", {"retry_at": ""})

    env2.publish([cid], accounts={"youtube": "acct2"}, per_day=5)
    post_b = env2.row(cid)["request_id"]
    assert post_b != post_a
    env2.woop.set_status(post_b, "PUBLISHED")
    publish_sync.sync_woopsocial(env2.db, env2.data_dir)

    media_a = env2.woop.posts[post_a]["content"][0]["media"][0]["mediaId"]
    out = woopsocial_space.free_space(env2.db, env2.data_dir, need_bytes=None, reason="button")
    assert media_a not in [f["media_id"] for f in out["freed"]]
    assert _children(env2, "acct1") == [(post_a, "FAILED")]
    assert Path(env2.db.get_clip(cid)["path"]).exists()


def test_free_space_frees_failed_post_reposted_to_the_same_channel(env2):
    cid = env2.clip(0, size=3000)
    env2.publish([cid], accounts={"youtube": "acct1"}, per_day=5)
    post_a = env2.row(cid)["request_id"]
    env2.woop.set_status(post_a, "FAILED", error="failed to send post to platform")
    publish_sync.sync_woopsocial(env2.db, env2.data_dir)
    env2.db.record_clip_publish(cid, "youtube", {"retry_at": ""})

    env2.publish([cid], accounts={"youtube": "acct1"}, per_day=5)
    post_b = env2.row(cid)["request_id"]
    env2.woop.set_status(post_b, "PUBLISHED")
    publish_sync.sync_woopsocial(env2.db, env2.data_dir)

    media_a = env2.woop.posts[post_a]["content"][0]["media"][0]["mediaId"]
    out = woopsocial_space.free_space(env2.db, env2.data_dir, need_bytes=None, reason="button")
    assert media_a in [f["media_id"] for f in out["freed"]]
    assert Path(env2.db.get_clip(cid)["path"]).exists()


# ---- a watched channel's re-send goes only where it failed --------------------


def test_background_resend_after_partial_failure_goes_to_the_failed_channel_only(env2):
    cid = env2.clip(0, size=3000)
    env2.publish([cid], once=True, per_day=5)
    post_a = env2.row(cid)["request_id"]
    env2.woop.set_status(post_a, "PUBLISHED", account_id="acct1")
    env2.woop.set_status(post_a, "FAILED", account_id="acct2",
                         error="failed to send post to platform")
    publish_sync.sync_woopsocial(env2.db, env2.data_dir)
    env2.db.record_clip_publish(cid, "youtube", {"retry_at": ""})   # as a watch row has
    assert env2.row(cid)["state"] == "failed"

    env2.publish([cid], once=True, per_day=5)
    assert len(_children(env2, "acct1")) == 1, "posted twice on the channel it went out on"
    assert len(_children(env2, "acct2")) == 2
    assert env2.row(cid)["account_id"] == "acct2"


def test_background_resend_stops_when_the_failed_entry_went_out_after_all(env2):
    cid = env2.clip(0, size=3000)
    env2.publish([cid], once=True, per_day=5)
    post_a = env2.row(cid)["request_id"]
    env2.woop.set_status(post_a, "FAILED", error="failed to send post to platform")
    publish_sync.sync_woopsocial(env2.db, env2.data_dir)
    env2.db.record_clip_publish(cid, "youtube", {"retry_at": ""})
    env2.woop.set_status(post_a, "PUBLISHED")   # retried on the site

    out = env2.publish([cid], once=True, per_day=5)
    assert not out["started"]
    assert len(env2.woop.posts) == 1
    assert env2.row(cid)["state"] == "published"


# ---- sends that waited for room keep to the daily plan ------------------------


def test_waiting_for_room_keeps_its_slot_and_the_daily_plan(env):
    ids = [env.clip(i, size=5000) for i in range(4)]
    env.woop.fill(1000)
    env.publish(ids, once=True, per_day=2)
    assert all(env.row(c)["state"] == "waiting_space" for c in ids)
    planned = [env.row(c)["scheduled_for"] for c in ids]
    assert len(set(planned)) == 4, "every waiting send was given the same time"

    env.woop.fill(10**9)
    publish_retry.nudge_waiting(env.db)
    publish_retry.run_due(env.db, env.data_dir,
                          now=datetime.now(timezone.utc) + timedelta(minutes=1))
    sent = [(p.get("schedule") or {}) for p in env.woop.posts.values()]
    assert len(sent) == 4
    assert all(s.get("type") == "SCHEDULE_FOR_LATER" for s in sent), sent
    times = sorted(s["scheduledFor"] for s in sent)
    assert len(set(times)) == 4
    # Never more than two on one day.
    days = [t[:10] for t in times]
    assert max(days.count(d) for d in set(days)) <= 2
    # The slots still ahead were kept. The first one is inside the
    # scheduler's lead time by now, so it takes the next free slot instead.
    for cid, was in list(zip(ids, planned))[1:]:
        assert _at(env.row(cid)["scheduled_for"]) == _at(was)


def test_waiting_for_room_past_slot_takes_the_next_free_one(env):
    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    env.publish([cid], once=True, per_day=2)
    assert env.row(cid)["state"] == "waiting_space"
    past = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(timespec="seconds")
    env.db.record_clip_publish(cid, "youtube", {"scheduled_for": past})

    env.woop.fill(10**9)
    publish_retry.nudge_waiting(env.db)
    publish_retry.run_due(env.db, env.data_dir,
                          now=datetime.now(timezone.utc) + timedelta(minutes=1))
    (post,) = env.woop.posts.values()
    assert post["schedule"]["type"] == "SCHEDULE_FOR_LATER"
    assert post["schedule"]["scheduledFor"] > datetime.now(timezone.utc).isoformat()


def test_waiting_for_room_with_no_time_still_posts_now(env):
    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    env.publish([cid], once=True)
    assert env.row(cid)["state"] == "waiting_space"
    assert env.row(cid)["scheduled_for"] == ""
    env.woop.fill(10**9)
    publish_retry.nudge_waiting(env.db)
    publish_retry.run_due(env.db, env.data_dir,
                          now=datetime.now(timezone.utc) + timedelta(minutes=1))
    (post,) = env.woop.posts.values()
    assert (post.get("schedule") or {}).get("type") != "SCHEDULE_FOR_LATER"
