"""A post to several platforms that is sent again uses one copy of the clip.

The retry worker and Try again send one (clip, platform) row at a time. Each
used to upload the clip afresh, so a post to YouTube and TikTok that waited
for room, or failed for a passing reason, left a copy per platform on
WoopSocial. Now the second platform takes the copy the first one's post uses
(reusable_media), never a freed one and never one older than the clip's file.
The space code keeps a shared copy until every post using it is published.

Against stand-ins on 127.0.0.1, never the real services.
"""

import json
import os
import time
from datetime import datetime, timedelta, timezone

import pytest
from fakes.publish_env import close_env, make_env

from server import publish_retry, publish_sync, woopsocial_service, woopsocial_space

TWO = ("youtube", "tiktok")


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch)
    yield e
    close_env(e)


def _later(minutes):
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def _uploads(env):
    """Every copy the app uploaded, freed or not (the ledger keeps them all)."""
    return len(env.ledger())


def _both_failed(env, cid):
    """A two-platform post whose children both failed for a passing reason."""
    env.publish([cid], platforms=TWO, once=False)
    post = env.row(cid)["request_id"]
    env.woop.set_status(post, "FAILED", error="platform server error, try again later")
    publish_sync.sync_woopsocial(env.db, env.data_dir)
    for platform in TWO:
        assert env.row(cid, platform)["state"] == "failed"
        assert env.row(cid, platform)["retry_at"]
    return post


def test_two_platforms_that_waited_for_room_share_one_copy(env):
    cid = env.clip(0, size=3000)
    env.woop.fill(1000)
    env.publish([cid], platforms=TWO, once=True)
    assert {env.row(cid, p)["state"] for p in TWO} == {"waiting_space"}
    assert _uploads(env) == 0
    env.woop.fill(10_000_000)

    out = publish_retry.run_due(env.db, env.data_dir, now=_later(45))

    assert [r["sent"] for r in out] == [True, True]
    assert _uploads(env) == 1
    assert len(env.woop.media) == 1
    media = {env.row(cid, p)["media_id"] for p in TWO}
    assert media == set(env.woop.media)
    # Two posts, one per platform, both carrying the one copy.
    assert len(env.woop.posts) == 2


def test_two_platforms_that_failed_share_one_new_copy(env):
    cid = env.clip(0, size=3000)
    first = _both_failed(env, cid)
    old_media = env.row(cid)["media_id"]

    out = publish_retry.run_due(env.db, env.data_dir, now=_later(45))

    assert [r["sent"] for r in out] == [True, True]
    assert _uploads(env) == 2          # the first send's, and one for both retries
    new = {env.row(cid, p)["media_id"] for p in TWO}
    assert len(new) == 1 and old_media not in new
    # The failed post's own copy is kept, not reused: WoopSocial keeps that
    # post, and its copy is freed once the re-posts have gone out.
    assert old_media in env.woop.media
    assert first not in {env.row(cid, p)["request_id"] for p in TWO}


def test_try_again_on_both_rows_shares_one_copy(env):
    cid = env.clip(0, size=3000)
    _both_failed(env, cid)
    # What /woopsocial/retry does: one retry_row per failed row of the clip.
    rows = [r for r in env.db.clip_publishes(cid) if r["state"] == "failed"]
    results = [publish_retry.retry_row(env.db, env.data_dir, r, by_person=True) for r in rows]

    assert [r["sent"] for r in results] == [True, True]
    assert _uploads(env) == 2
    assert len({env.row(cid, p)["media_id"] for p in TWO}) == 1


def test_try_again_route_shares_one_copy(env):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core.state import StateDB
    from server import woopsocial_api

    cid = env.clip(0, size=3000)
    _both_failed(env, cid)
    app = FastAPI()
    woopsocial_api.install(app, config={}, db=lambda: StateDB(env.tmp / "state.db"),
                           data_dir=env.data_dir)
    got = TestClient(app).post("/woopsocial/retry", json={"clip_id": cid})

    assert got.status_code == 200, got.text
    assert [r["sent"] for r in got.json()["results"]] == [True, True]
    assert _uploads(env) == 2
    assert len({env.row(cid, p)["media_id"] for p in TWO}) == 1


def test_rows_due_at_different_times_still_share_one_copy(env):
    cid = env.clip(0, size=3000)
    _both_failed(env, cid)
    # TikTok's retry is not due yet: only YouTube goes now.
    env.db.record_clip_publish(cid, "tiktok", {"retry_at": "2099-01-01T00:00:00Z"})
    publish_retry.run_due(env.db, env.data_dir, now=_later(45))
    assert _uploads(env) == 2
    youtube_post = env.row(cid)["request_id"]
    env.woop.set_status(youtube_post, "PUBLISHED")
    publish_sync.sync_woopsocial(env.db, env.data_dir)
    assert env.row(cid)["state"] == "published"

    env.db.record_clip_publish(cid, "tiktok", {"retry_at": "2000-01-01T00:00:00Z"})
    out = publish_retry.run_due(env.db, env.data_dir, now=_later(45))

    assert [r["sent"] for r in out] == [True]
    assert _uploads(env) == 2
    assert env.row(cid, "tiktok")["media_id"] == env.row(cid)["media_id"]


def test_a_freed_copy_is_never_reused(env):
    cid = env.clip(0, size=3000)
    _both_failed(env, cid)
    env.db.record_clip_publish(cid, "tiktok", {"retry_at": "2099-01-01T00:00:00Z"})
    publish_retry.run_due(env.db, env.data_dir, now=_later(45))
    shared = env.row(cid)["media_id"]
    env.woop.set_status(env.row(cid)["request_id"], "PUBLISHED")
    publish_sync.sync_woopsocial(env.db, env.data_dir)
    freed = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert shared in {f["media_id"] for f in freed["freed"]}
    assert shared not in env.woop.media

    env.db.record_clip_publish(cid, "tiktok", {"retry_at": "2000-01-01T00:00:00Z"})
    out = publish_retry.run_due(env.db, env.data_dir, now=_later(45))

    assert [r["sent"] for r in out] == [True]
    assert _uploads(env) == 3          # uploaded again from the clip in Clips Kitty
    again = env.row(cid, "tiktok")["media_id"]
    assert again and again != shared and again in env.woop.media
    # The clip itself was never touched.
    clip = env.db.get_clip(cid)
    assert clip is not None and os.path.exists(clip["path"])


def test_a_copy_older_than_the_clip_file_is_never_reused(env):
    cid = env.clip(0, size=3000)
    _both_failed(env, cid)
    env.db.record_clip_publish(cid, "tiktok", {"retry_at": "2099-01-01T00:00:00Z"})
    publish_retry.run_due(env.db, env.data_dir, now=_later(45))
    shared = env.row(cid)["media_id"]
    # The clip was rendered again after that upload.
    path = env.db.get_clip(cid)["path"]
    later = time.time() + 120
    os.utime(path, (later, later))

    env.db.record_clip_publish(cid, "tiktok", {"retry_at": "2000-01-01T00:00:00Z"})
    publish_retry.run_due(env.db, env.data_dir, now=_later(45))

    assert _uploads(env) == 3
    assert env.row(cid, "tiktok")["media_id"] != shared


def test_a_shared_copy_is_freed_only_when_every_post_using_it_is_published(env):
    cid = env.clip(0, size=3000)
    env.woop.fill(1000)
    env.publish([cid], platforms=TWO, once=True)
    env.woop.fill(10_000_000)
    publish_retry.run_due(env.db, env.data_dir, now=_later(45))
    shared = env.row(cid)["media_id"]
    assert env.row(cid, "tiktok")["media_id"] == shared

    # YouTube's post is out, TikTok's is still waiting: the copy stays.
    env.woop.set_status(env.row(cid)["request_id"], "PUBLISHED")
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert out["count"] == 0 and shared in env.woop.media
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=10**9, reason="auto")
    assert out["count"] == 0 and shared in env.woop.media

    # TikTok's failed: still kept, it may be sent again.
    env.woop.set_status(env.row(cid, "tiktok")["request_id"], "FAILED",
                        error="platform server error, try again later")
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert out["count"] == 0 and shared in env.woop.media

    # Every post using it is published: now it may go.
    env.woop.set_status(env.row(cid, "tiktok")["request_id"], "PUBLISHED")
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert [f["media_id"] for f in out["freed"]] == [shared]
    assert os.path.exists(env.db.get_clip(cid)["path"])


def test_an_interrupted_send_on_a_shared_copy_never_takes_the_other_post(env):
    """A send that reused YouTube's copy stopped before TikTok's post was made.
    Settling it must not adopt YouTube's post as TikTok's."""
    cid = env.clip(0, size=3000)
    env.publish([cid], platforms=("youtube",), once=True)
    shared = env.row(cid)["media_id"]
    env.db.record_clip_publish(cid, "tiktok", {
        "provider": "woopsocial", "state": "sending", "media_id": shared, "request_id": "",
    })
    env.db.conn.execute("UPDATE clip_publishes SET updated_at = '2000-01-01T00:00:00' "
                        "WHERE clip_id = ? AND platform = 'tiktok'", (cid,))
    env.db.conn.commit()

    out = woopsocial_service.reconcile_sending(env.db, env.data_dir)

    assert out == {"adopted": 0, "failed": 1}
    assert env.row(cid, "tiktok")["state"] == "failed"
    assert env.row(cid, "tiktok")["request_id"] == ""


def test_an_interrupted_send_on_a_shared_copy_finds_its_own_post(env):
    cid = env.clip(0, size=3000)
    env.publish([cid], platforms=("youtube",), once=True)
    shared = env.row(cid)["media_id"]
    tiktok = next(a["id"] for a in env.woop.accounts if a["platform"] == "TIKTOK")
    made = env.woop.make_post_by_hand(shared, tiktok)
    env.db.record_clip_publish(cid, "tiktok", {
        "provider": "woopsocial", "state": "sending", "media_id": shared, "request_id": "",
    })
    env.db.conn.execute("UPDATE clip_publishes SET updated_at = '2000-01-01T00:00:00' "
                        "WHERE clip_id = ? AND platform = 'tiktok'", (cid,))
    env.db.conn.commit()

    out = woopsocial_service.reconcile_sending(env.db, env.data_dir)

    assert out == {"adopted": 1, "failed": 0}
    assert env.row(cid, "tiktok")["request_id"] == made
    assert env.row(cid)["request_id"] != made


def test_a_retry_that_waits_for_room_again_keeps_its_plan(env):
    cids = [env.clip(i, size=3000) for i in range(3)]
    env.woop.fill(1000)
    env.publish(cids, once=True, per_day=2)
    before = json.loads(env.row(cids[2])["send_spec"])["plan"]
    assert before["per_day"] == 2

    publish_retry.retry_row(env.db, env.data_dir, env.row(cids[2]), now=_later(45))

    after = env.row(cids[2])
    assert after["state"] == "waiting_space"
    assert json.loads(after["send_spec"]).get("plan") == before


def _fail(env, cid, platforms, error="platform server error, try again later"):
    """These platforms' current posts failed, each on its own account."""
    for p in platforms:
        row = env.row(cid, p)
        env.woop.set_status(row["request_id"], "FAILED", error=error,
                            account_id=row["account_id"].split(",")[0])
    publish_sync.sync_woopsocial(env.db, env.data_dir)


def _publish_all(env, cid):
    for p in TWO:
        row = env.row(cid, p)
        env.woop.set_status(row["request_id"], "PUBLISHED",
                            account_id=row["account_id"].split(",")[0])
    publish_sync.sync_woopsocial(env.db, env.data_dir)


def test_a_shared_copy_whose_older_post_failed_is_freed_once_the_repost_is_out(env):
    """The ledger names only the newest post on a shared copy. A failed older
    post on it is still found through its media, so once the re-post on its
    account is published the copy is no longer held for good."""
    cid = env.clip(0, size=3000)
    env.woop.fill(1000)
    env.publish([cid], platforms=TWO, once=True)
    env.woop.fill(10_000_000)
    publish_retry.run_due(env.db, env.data_dir, now=_later(45))
    shared = env.row(cid)["media_id"]
    assert env.row(cid, "tiktok")["media_id"] == shared
    # TikTok goes out; YouTube's post fails for a passing reason, is sent
    # again, and that re-post goes out.
    env.woop.set_status(env.row(cid, "tiktok")["request_id"], "PUBLISHED")
    _fail(env, cid, ("youtube",))
    publish_retry.run_due(env.db, env.data_dir, now=_later(60 * 24))
    assert env.row(cid)["media_id"] != shared
    _publish_all(env, cid)

    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")

    assert shared in [f["media_id"] for f in out["freed"]]
    assert not env.woop.media
    assert os.path.exists(env.db.get_clip(cid)["path"])


def test_every_copy_is_freed_after_failed_rounds_once_all_posts_are_out(env):
    cid = env.clip(0, size=3000)
    env.publish([cid], platforms=TWO, once=False)
    for n in (1, 2):
        _fail(env, cid, TWO)
        publish_retry.run_due(env.db, env.data_dir, now=_later(60 * 24 * n))
    _publish_all(env, cid)
    assert len(env.woop.media) == 3

    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")

    assert out["count"] == 3
    assert not env.woop.media
    assert os.path.exists(env.db.get_clip(cid)["path"])


def _youtube_out_tiktok_later(env, cid):
    """Both failed; YouTube's retry (new copy) published; TikTok not yet due."""
    _both_failed(env, cid)
    env.db.record_clip_publish(cid, "tiktok", {"retry_at": "2099-01-01T00:00:00Z"})
    publish_retry.run_due(env.db, env.data_dir, now=_later(45))
    env.woop.set_status(env.row(cid)["request_id"], "PUBLISHED")
    publish_sync.sync_woopsocial(env.db, env.data_dir)
    assert env.row(cid)["state"] == "published"
    return env.row(cid)["media_id"]


def _tiktok_posts(env):
    return [p for p in env.woop.posts.values()
            if any(c["platform"] == "TIKTOK" for c in p["socialAccountPosts"])]


def test_a_refused_send_on_a_shared_copy_lets_go_of_it_and_try_again_sends(env, monkeypatch):
    from publish import woopsocial as woop_client

    cid = env.clip(0, size=3000)
    shared = _youtube_out_tiktok_later(env, cid)
    before = len(_tiktok_posts(env))
    real = woop_client.WoopSocialClient.create_post
    calls = {"n": 0}

    def refuse_once(self, body):
        calls["n"] += 1
        if calls["n"] == 1:
            raise woop_client._classify(403, {"code": "FORBIDDEN", "message": "caption refused"}, "")
        return real(self, body)

    monkeypatch.setattr(woop_client.WoopSocialClient, "create_post", refuse_once)
    env.db.record_clip_publish(cid, "tiktok", {"retry_at": "2000-01-01T00:00:00Z"})
    publish_retry.run_due(env.db, env.data_dir, now=_later(45))
    row = env.row(cid, "tiktok")
    assert row["state"] == "failed" and not row["request_id"]
    assert row["media_id"] == ""   # the shared copy is not this row's
    assert env.row(cid)["media_id"] == shared   # YouTube's row keeps it

    out = publish_retry.retry_row(env.db, env.data_dir, row, by_person=True)

    assert out["sent"] is True, out
    assert len(_tiktok_posts(env)) == before + 1
    assert env.row(cid, "tiktok")["media_id"] == shared   # shared again, no new copy
    assert env.row(cid)["state"] == "published"


def test_settling_a_row_on_a_shared_copy_never_adopts_the_other_platforms_post(env):
    """A failed row that still carries a shared copy with no post of its own:
    asking WoopSocial first must not take YouTube's post as TikTok's and stop."""
    cid = env.clip(0, size=3000)
    shared = _youtube_out_tiktok_later(env, cid)
    youtube_post = env.row(cid)["request_id"]
    env.db.record_clip_publish(cid, "tiktok", {
        "state": "failed", "media_id": shared, "request_id": "", "retry_at": "",
    })

    verdict, _ = publish_retry._woop_settle_first(env.db, env.data_dir, env.row(cid, "tiktok"))
    assert verdict == "send"
    assert env.row(cid, "tiktok")["request_id"] == ""
    assert env.row(cid)["request_id"] == youtube_post

    before = len(_tiktok_posts(env))
    out = publish_retry.retry_row(env.db, env.data_dir, env.row(cid, "tiktok"), by_person=True)
    assert out["sent"] is True, out
    assert len(_tiktok_posts(env)) == before + 1


def test_settling_a_row_on_a_shared_copy_still_finds_its_own_post(env):
    cid = env.clip(0, size=3000)
    shared = _youtube_out_tiktok_later(env, cid)
    tiktok = next(a["id"] for a in env.woop.accounts if a["platform"] == "TIKTOK")
    made = env.woop.make_post_by_hand(shared, tiktok)
    env.db.record_clip_publish(cid, "tiktok", {
        "state": "failed", "media_id": shared, "request_id": "", "retry_at": "",
    })

    verdict, _ = publish_retry._woop_settle_first(env.db, env.data_dir, env.row(cid, "tiktok"))

    assert verdict == "stop"
    assert env.row(cid, "tiktok")["request_id"] == made
    assert env.row(cid)["request_id"] != made


def _account(env, platform):
    return next(a["id"] for a in env.woop.accounts if a["platform"] == platform.upper())


def _refuse_first_create(monkeypatch, status, body):
    """WoopSocial refuses the first post creation, after the upload landed."""
    from publish import woopsocial as woop_client

    real = woop_client.WoopSocialClient.create_post
    calls = {"n": 0}

    def refuse_once(self, post):
        calls["n"] += 1
        if calls["n"] == 1:
            raise woop_client._classify(status, body, "")
        return real(self, post)

    monkeypatch.setattr(woop_client.WoopSocialClient, "create_post", refuse_once)


def test_a_post_refused_at_creation_then_try_again_on_both_rows_uses_one_copy(env, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core.state import StateDB
    from server import woopsocial_api

    cid = env.clip(0, size=3000)
    _refuse_first_create(monkeypatch, 403, {"code": "FORBIDDEN", "message": "caption refused"})
    env.publish([cid], platforms=TWO, once=True)
    assert {env.row(cid, p)["state"] for p in TWO} == {"failed"}
    assert _uploads(env) == 1
    app = FastAPI()
    woopsocial_api.install(app, config={}, db=lambda: StateDB(env.tmp / "state.db"),
                           data_dir=env.data_dir)

    got = TestClient(app).post("/woopsocial/retry", json={"clip_id": cid})

    assert got.status_code == 200, got.text
    assert [r["sent"] for r in got.json()["results"]] == [True, True]
    assert _uploads(env) == 1
    assert len({env.row(cid, p)["media_id"] for p in TWO}) == 1
    assert all(env.row(cid, p)["request_id"] for p in TWO)


def test_a_post_refused_for_the_days_limit_then_the_retry_worker_uses_one_copy(env, monkeypatch):
    cid = env.clip(0, size=3000)
    _refuse_first_create(monkeypatch, 400, {
        "code": "VALIDATION_FAILED",
        "message": "Posting restricted: limit reached in the past 24 hours"})
    env.publish([cid], platforms=TWO, once=True)
    assert all(env.row(cid, p)["retry_at"] for p in TWO)

    out = publish_retry.run_due(env.db, env.data_dir, now=_later(60 * 24 * 2))

    assert [r["sent"] for r in out] == [True, True]
    assert _uploads(env) == 1
    assert len({env.row(cid, p)["media_id"] for p in TWO}) == 1


def test_two_platforms_told_full_at_post_creation_share_the_one_copy(env):
    cid = env.clip(0, size=3000)
    env.woop.full_on_post = True
    env.publish([cid], platforms=TWO, once=True)
    assert {env.row(cid, p)["state"] for p in TWO} == {"waiting_space"}
    assert _uploads(env) == 1
    for p in TWO:
        env.db.record_clip_publish(cid, p, {"retry_at": "2000-01-01T00:00:00Z"})

    out = publish_retry.run_due(env.db, env.data_dir, now=_later(600))

    assert [r["sent"] for r in out] == [True, True]
    assert _uploads(env) == 1
    assert len({env.row(cid, p)["media_id"] for p in TWO}) == 1


def test_a_send_that_waited_on_a_shared_copy_posts_on_that_copy(env):
    cid = env.clip(0, size=3000)
    env.publish([cid], platforms=("youtube",), once=True)
    env.woop.set_status(env.row(cid)["request_id"], "PUBLISHED")
    publish_sync.sync_woopsocial(env.db, env.data_dir)
    shared = env.row(cid)["media_id"]
    env.woop.full_on_post = True
    env.publish([cid], platforms=("tiktok",), once=True)
    assert env.row(cid, "tiktok")["state"] == "waiting_space"
    assert env.row(cid, "tiktok")["media_id"] == shared
    woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert shared in env.woop.media   # kept while a post waits on it
    env.db.record_clip_publish(cid, "tiktok", {"retry_at": "2000-01-01T00:00:00Z"})

    out = publish_retry.run_due(env.db, env.data_dir, now=_later(600))

    assert [r["sent"] for r in out] == [True]
    assert env.row(cid, "tiktok")["request_id"]
    assert env.row(cid, "tiktok")["media_id"] == shared
    assert _uploads(env) == 1


def test_one_platform_of_a_post_failed_and_sent_again_frees_both_copies(env):
    """YouTube published on the post, TikTok's entry failed and was sent again
    on a new copy, which published. YouTube's row still following the post
    must not keep TikTok's failed entry, and so the first copy, busy for good."""
    cid = env.clip(0, size=3000)
    env.publish([cid], platforms=TWO, once=True)
    first = env.row(cid)["request_id"]
    assert env.row(cid, "tiktok")["request_id"] == first
    env.woop.set_status(first, "PUBLISHED", account_id=_account(env, "youtube"))
    env.woop.set_status(first, "FAILED", error="platform server error, try again later",
                        account_id=_account(env, "tiktok"))
    publish_sync.sync_woopsocial(env.db, env.data_dir)
    assert env.row(cid, "tiktok")["retry_at"]
    publish_retry.run_due(env.db, env.data_dir, now=_later(60 * 24))
    again = env.row(cid, "tiktok")["request_id"]
    assert again and again != first
    env.woop.set_status(again, "PUBLISHED", account_id=_account(env, "tiktok"))
    publish_sync.sync_woopsocial(env.db, env.data_dir)

    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")

    assert out["count"] == 2
    assert not env.woop.media
    assert os.path.exists(env.db.get_clip(cid)["path"])
