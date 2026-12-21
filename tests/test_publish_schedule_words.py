"""What the Schedule window can say about a post: which clip a post deleted
on the site was, which channel a post that hasn't gone out is for, and
that Try again keeps a planned time that is still ahead.

Against stand-ins on 127.0.0.1, never the real services.
"""

from datetime import datetime, timedelta, timezone

import pytest
from fakes.publish_env import close_env, make_env

from server import publish_retry, publish_sync
from server import woopsocial_service as woop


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


def _at(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _start(days=2):
    return (datetime.now(timezone.utc) + timedelta(days=days)).replace(
        hour=12, minute=0, second=0, microsecond=0).isoformat()


def test_one_post_to_two_platforms_deleted_there_is_one_clip_named_with_its_service(env):
    cid = env.clip(0)
    env.publish([cid], platforms=("youtube", "tiktok"), per_day=5)
    env.woop.delete_post(env.row(cid)["request_id"])

    out = publish_sync.sync(env.db, env.data_dir, provider="woopsocial")

    assert out["removed"] == 2   # rows, as before
    assert out["removed_posts"] == [{"clip_id": cid, "provider": "woopsocial",
                                     "title": "Clip hook 0"}]


def test_nothing_removed_names_nothing(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    out = publish_sync.sync(env.db, env.data_dir)
    assert out["removed"] == 0 and out["removed_posts"] == []


def test_account_names_reads_the_chosen_ids():
    rows = [{"id": "a1", "username": "one", "platform": "youtube"},
            {"id": "a2", "username": "@two", "platform": "youtube"}]
    assert woop.account_names(rows, {"youtube": "a1"}, "youtube") == "one"
    assert woop.account_names(rows, {"youtube": ["a1", "a2"]}, "youtube") == "one, @two"
    # Not known: nothing rather than a guess.
    assert woop.account_names(rows, {"youtube": "a9"}, "youtube") == ""
    assert woop.account_names(None, {"youtube": "a1"}, "youtube") == ""
    assert woop.account_names(rows, {}, "youtube") == ""


def test_a_post_waiting_for_room_says_which_channel_it_is_for(env2):
    old = env2.clip(0)
    env2.publish([old], per_day=5)
    env2.woop.fill(env2.woop.used())   # exactly full, and nothing posted to free
    new = env2.clip(1)
    out = env2.publish([new], per_day=5, accounts={"youtube": "acct2"})
    assert out["waiting"], out
    row = env2.row(new)
    assert row["state"] == "waiting_space"
    assert row["account_label"] == "channel2"


def test_a_background_send_that_waits_for_room_says_its_channels(env2):
    old = env2.clip(0)
    env2.publish([old], per_day=5)
    env2.woop.fill(env2.woop.used())
    new = env2.clip(1)
    env2.publish([new], per_day=5, once=True)
    row = env2.row(new)
    assert row["state"] == "waiting_space"
    assert row["account_label"] == "channel1, @channel2"


def test_try_again_on_a_post_that_failed_before_its_time_keeps_that_time(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5, start_at=_start())
    planned = env.row(cid)["scheduled_for"]
    env.woop.set_status(env.row(cid)["request_id"], "FAILED",
                        error="social account disconnected, reconnect")
    publish_sync.sync(env.db, env.data_dir)
    assert env.row(cid)["state"] == "failed"

    out = publish_retry.retry_row(env.db, env.data_dir, env.row(cid), by_person=True)

    assert out["sent"] is True
    assert _at(env.row(cid)["scheduled_for"]) == _at(planned)
    sent = env.woop.posts[env.row(cid)["request_id"]]
    assert _at(sent["schedule"]["scheduledFor"]) == _at(planned)


def test_try_again_on_a_post_whose_time_has_passed_still_goes_now(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5, start_at=_start())
    env.woop.set_status(env.row(cid)["request_id"], "FAILED",
                        error="social account disconnected, reconnect")
    publish_sync.sync(env.db, env.data_dir)
    later = _at(env.row(cid)["scheduled_for"]) + timedelta(hours=1)

    out = publish_retry.retry_row(env.db, env.data_dir, env.row(cid), by_person=True, now=later)

    assert out["sent"] is True
    assert env.row(cid)["scheduled_for"] == ""
