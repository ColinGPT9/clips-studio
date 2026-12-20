"""Failed posts (#347): a reason, a bounded retry, never a duplicate.

Against stand-ins on 127.0.0.1, never the real services.
"""

from datetime import datetime, timedelta, timezone

import pytest
from fakes.publish_env import close_env, make_env

from publish.errors import AuthRequired, StorageFull
from server import publish_retry, publish_sync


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


def _post(env, cid, platform="youtube"):
    return env.row(cid, platform)["request_id"]


def _later(hours):
    return datetime.now(timezone.utc) + timedelta(hours=hours)


@pytest.mark.parametrize("text,exc,kind", [
    ("WoopSocial had a server error.", None, "transient"),
    ("API returned status 429. rate_limit", None, "transient"),
    ("organization posting restricted: org 1 has published 5 YOUTUBE posts in the past 24 hours, "
     "limit is 5", None, "daily_limit"),
    ("WoopSocial allows 5 YouTube posts a day on your plan, and they were used.", None, "daily_limit"),
    ("WoopSocial did not accept that API key.", AuthRequired("x"), "needs_person"),
    ("social account disconnected", None, "needs_person"),
    ("no room", StorageFull("x"), "space"),
    ("something odd", None, "unknown"),
])
def test_kinds(text, exc, kind):
    assert publish_retry.kind_of("woopsocial", text, exc) == kind


def test_a_timeout_after_the_post_was_made_is_never_retried_by_itself():
    assert publish_retry.kind_of("woopsocial", "WoopSocial did not respond in time.", after_post=True) == "unknown"
    assert publish_retry.next_retry_at("unknown", 0) == ""


def test_transient_failure_retries_at_most_three_times(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    for attempt in range(5):
        env.woop.set_status(_post(env, cid), "FAILED", error="WoopSocial had a server error.")
        publish_sync.sync(env.db, env.data_dir)
        row = env.row(cid)
        if attempt < 3:
            assert row["retry_at"], attempt
            ran = publish_retry.run_due(env.db, env.data_dir, now=_later(7))
            assert ran and ran[0]["sent"], ran
        else:
            assert row["retry_at"] == ""
            assert publish_retry.run_due(env.db, env.data_dir, now=_later(7)) == []
    assert len(env.woop.posts) == 4       # the first post and three retries
    assert env.row(cid)["state"] == "failed"
    assert "server error" in env.row(cid)["error"]


def test_no_retry_when_the_post_went_out_after_all(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    env.woop.set_status(_post(env, cid), "FAILED", error="WoopSocial had a server error.")
    publish_sync.sync(env.db, env.data_dir)
    env.woop.set_status(_post(env, cid), "PUBLISHED")
    env.woop.log.clear()
    out = publish_retry.run_due(env.db, env.data_dir, now=_later(1))
    assert out[0]["sent"] is False
    assert not env.woop.requests("POST", "/posts")
    assert env.row(cid)["state"] == "published"


def test_needs_person_is_never_automatic_but_try_again_works(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    env.woop.set_status(_post(env, cid), "FAILED", error="social account disconnected, reconnect")
    publish_sync.sync(env.db, env.data_dir)
    assert env.row(cid)["retry_at"] == ""
    assert publish_retry.run_due(env.db, env.data_dir, now=_later(48)) == []
    out = publish_retry.retry_row(env.db, env.data_dir, env.row(cid), by_person=True)
    assert out["sent"] is True
    assert env.row(cid)["state"] == "queued"
    assert len(env.woop.posts) == 2


def test_daily_limit_goes_once_into_the_next_free_slot(env):
    ids = [env.clip(i) for i in range(2)]
    env.publish(ids, per_day=5)
    env.woop.set_status(_post(env, ids[0]), "FAILED",
                        error="organization posting restricted: org 1 has published 5 YOUTUBE posts "
                              "in the past 24 hours, limit is 5")
    publish_sync.sync(env.db, env.data_dir)
    assert env.row(ids[0])["error_kind"] == "daily_limit"
    out = publish_retry.run_due(env.db, env.data_dir, now=_later(1))
    assert out[0]["sent"]
    new_time = datetime.fromisoformat(env.row(ids[0])["scheduled_for"].replace("Z", "+00:00"))
    assert new_time >= _later(1) + timedelta(hours=23, minutes=59)
    # Failing again: no second automatic retry.
    env.woop.set_status(_post(env, ids[0]), "FAILED", error="posting restricted ... published 5 YOUTUBE "
                        "posts in the past 24 hours")
    publish_sync.sync(env.db, env.data_dir)
    assert env.row(ids[0])["retry_at"] == ""


def test_a_retry_goes_only_to_the_account_that_failed(env2):
    cid = env2.clip(0)
    env2.publish([cid], per_day=5)
    post = _post(env2, cid)
    env2.woop.set_status(post, "PUBLISHED", account_id="acct1")
    env2.woop.set_status(post, "FAILED", account_id="acct2", error="WoopSocial had a server error.")
    publish_sync.sync(env2.db, env2.data_dir)
    assert env2.row(cid)["state"] == "failed"
    publish_retry.run_due(env2.db, env2.data_dir, now=_later(1))
    newest = env2.woop.posts[_post(env2, cid)]
    assert [c["socialAccountId"] for c in newest["socialAccountPosts"]] == ["acct2"]


def test_a_repost_made_on_woopsocial_is_found_and_not_sent_again(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    post = _post(env, cid)
    env.woop.set_status(post, "FAILED", error="WoopSocial had a server error.")
    publish_sync.sync(env.db, env.data_dir)
    media = env.woop.posts[post]["content"][0]["media"][0]["mediaId"]
    theirs = env.woop.make_post_by_hand(media, "acct1", status="NOT_STARTED")
    before = len(env.woop.posts)
    out = publish_retry.run_due(env.db, env.data_dir, now=_later(1))
    assert out[0]["sent"] is False
    assert len(env.woop.posts) == before
    assert env.row(cid)["request_id"] == theirs


def test_uploadpost_retry_uses_their_retry_not_a_new_upload(tmp_path, env):
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core.state import StateDB
    from server import uploadpost_api

    app = FastAPI()
    uploadpost_api.install(app, config={}, db=lambda: StateDB(tmp_path / "state.db"), data_dir=env.data_dir)
    c = TestClient(app, base_url="http://127.0.0.1")
    cid = env.clip(0)
    c.post(f"/uploadpost/clips/{cid}/publish", json={"platforms": ["youtube"], "title": "T"})
    env.up.set_platform(env.row(cid)["request_id"], "youtube", "failed")
    env.db.record_clip_publish(cid, "youtube", {"state": "failed", "error": "Upload-Post had a server error."})
    publish_retry.after_failure(env.db, cid, "youtube", "Upload-Post had a server error.")
    uploads = len(env.up.uploads)
    out = publish_retry.run_due(env.db, env.data_dir, now=_later(1))
    assert out[0]["sent"] is True
    assert len(env.up.uploads) == uploads
    assert env.up.requests("POST", "/api/uploadposts/posts/retry")


def test_one_rejected_watch_post_is_sent_again_exactly_once(env):
    """Watched channels re-send rejected posts themselves; the retry worker
    leaves their rows alone, so there is one re-send, not two."""
    cid = env.clip(0, video="watched1")
    env.db.conn.execute(
        "INSERT INTO watch_items (watch_id, video_id, created_at, updated_at) "
        "VALUES (1, 'watched1', '2026-12-18T00:00:00', '2026-12-18T00:00:00')")
    env.db.conn.commit()
    env.publish([cid], per_day=5, once=True)
    env.woop.set_status(_post(env, cid), "FAILED", error="WoopSocial had a server error.")
    publish_sync.sync(env.db, env.data_dir)
    assert env.row(cid)["error_kind"] == "transient"
    assert env.row(cid)["retry_at"] == ""
    assert publish_retry.run_due(env.db, env.data_dir, now=_later(10)) == []
    # The watch's own re-send (publish_clips once) goes through, once.
    before = len(env.woop.posts)
    env.publish([cid], per_day=5, once=True)
    env.publish([cid], per_day=5, once=True)
    assert len(env.woop.posts) == before + 1


def test_a_removed_post_is_not_sent_again_by_a_background_run(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5, once=True)
    env.woop.delete_post(_post(env, cid))
    publish_sync.sync(env.db, env.data_dir)
    assert env.row(cid)["state"] == "removed"
    before = len(env.woop.posts)
    out = env.publish([cid], per_day=5, once=True)
    assert out["skipped"][0]["reason"] == "already sent"
    assert len(env.woop.posts) == before
    # The person's own Publish does repost it.
    env.publish([cid], per_day=5)
    assert len(env.woop.posts) == before + 1
