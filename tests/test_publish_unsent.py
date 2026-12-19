"""A person's publish that doesn't go out at once stays in the schedule.

Seen in a desktop test: a clip published while WoopSocial was full was dropped
with "skipped"; a post sent right away left the schedule, link and all, once
it was posted; and a post that failed on Upload-Post said only "failed".

Against stand-ins of WoopSocial and Upload-Post on 127.0.0.1. Fake keys only.
Not tested on WoopSocial or Upload-Post.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fakes.publish_env import close_env, make_env

from core.state import StateDB
from server import posts, publish_retry, publish_sync
from server import woopsocial_service as woop

TWO = ("youtube", "tiktok")
BUSY = (500, {"code": "INTERNAL_ERROR", "message": "Something went wrong"})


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


@pytest.fixture
def client(tmp_path, env):
    return _client(tmp_path, env)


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


def _later(**kwargs):
    return datetime.now(timezone.utc) + timedelta(**kwargs)


def _at(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def _schedule(c):
    return c.get("/publish/schedule").json()["posts"]


def _fail_create(env, monkeypatch, times=1):
    """The next post creations answer a server error; the uploads land."""
    from publish import woopsocial as ws

    real = ws.WoopSocialClient.create_post
    left = [times]

    def create(self, body):
        if left[0]:
            left[0] -= 1
            raise ws._classify(*BUSY, "")
        return real(self, body)

    monkeypatch.setattr(ws.WoopSocialClient, "create_post", create)


# ---- F1: published while WoopSocial is full ------------------------------------


def test_published_while_full_goes_out_once_there_is_room(client, env):
    cid = env.clip(0, size=5000)
    file = Path(env.db.get_clip(cid)["path"])
    before = file.read_bytes()
    env.woop.fill(1000)
    out = client.post("/woopsocial/batch", json={
        "clip_ids": [cid], "platforms": list(TWO), "per_day": 5}).json()
    assert out["started"] == [] and out["skipped"] == []
    assert out["waiting"][0]["clip_id"] == cid
    shown = _schedule(client)
    assert {p["platform"] for p in shown} == set(TWO)
    assert {p["state"] for p in shown} == {"waiting_space"}
    planned = env.row(cid)["scheduled_for"]
    assert planned

    # Room was made on WoopSocial's site; nothing else went out. Refresh.
    env.woop.fill(10**9)
    client.post("/publish/sync", json={"retry_waiting": True})
    publish_retry.run_due(env.db, env.data_dir)
    assert {env.row(cid, p)["state"] for p in TWO} == {"queued"}
    assert len(env.ledger()) == 1, "one copy for both platforms"
    accounts = [c["socialAccountId"] for p in env.woop.posts.values()
                for c in p["socialAccountPosts"]]
    assert len(accounts) == len(set(accounts)) == 2
    assert file.read_bytes() == before


def test_the_timed_sync_leaves_waiting_posts_to_their_own_times(client, env):
    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    env.publish([cid])
    due = env.row(cid)["retry_at"]
    client.post("/publish/sync", json={})
    assert env.row(cid)["retry_at"] == due
    assert publish_retry.due(env.db) == []


def test_a_days_tries_are_spread_so_later_room_is_still_used(env):
    now = _later()
    waits = []
    for _ in range(publish_retry.SPACE_PER_DAY):
        at = _at(publish_retry.space_retry_at(env.db, 1, "youtube", now=now))
        waits.append((at - now).total_seconds() / 3600)
        now = at
        publish_retry.note_space_try(env.db, 1, "youtube", now=now)
    assert waits == sorted(waits) and waits[0] == pytest.approx(0.5, abs=0.01)
    assert sum(waits) > 18


def test_single_publish_while_full_waits_too_and_keeps_what_it_said(client, env):
    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    when = _later(days=2).isoformat(timespec="seconds")
    r = client.post(f"/woopsocial/clips/{cid}/publish", json={
        "platforms": ["youtube"], "title": "My title", "description": "Words",
        "overrides": {"youtube": {"privacy": "unlisted"}}, "scheduled_date": when})
    assert r.status_code == 200, r.text
    assert r.json()["waiting"] == woop.WAITING_FOR_ROOM
    assert env.row(cid)["visibility"] == "unlisted"
    env.woop.fill(10**9)
    assert client.post("/publish/retry", json={"clip_id": cid}).json()["results"][0]["sent"]
    (post,) = env.woop.posts.values()
    assert _at(post["schedule"]["scheduledFor"]) == _at(when)
    assert "Words" in post["content"][0]["text"]
    assert env.row(cid)["visibility"] == "unlisted" or "unlisted" in env.row(cid)["send_spec"]


def test_a_persons_try_again_does_not_use_up_the_automatic_tries(client, env):
    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    env.publish([cid])
    for _ in range(3):
        got = client.post("/publish/retry", json={"clip_id": cid}).json()["results"][0]
        assert got["sent"] is False and got["reason"] == woop.WAITING_FOR_ROOM
    assert publish_retry.space_tries_today(env.db, cid, "youtube") == 0
    assert env.row(cid)["state"] == "waiting_space" and env.row(cid)["retry_at"]


# ---- F1: the service was busy on the first send ---------------------------------


def test_a_server_error_on_the_first_send_is_retried_on_the_same_copy(env, monkeypatch):
    cid = env.clip(0)
    _fail_create(env, monkeypatch)
    out = env.publish([cid], platforms=TWO, per_day=5)
    assert out["skipped"] == [] and "tries again by itself" in out["waiting"][0]["reason"]
    slot = env.row(cid)["scheduled_for"]
    for p in TWO:
        assert env.row(cid, p)["state"] == "failed" and env.row(cid, p)["retry_at"]
        assert env.row(cid, p)["media_id"]
    # Its place in the plan is held for the retry.
    assert slot in woop.committed_times(env.db)
    publish_retry.run_due(env.db, env.data_dir, now=_later(hours=1))
    assert {env.row(cid, p)["state"] for p in TWO} == {"queued"}
    assert len(env.ledger()) == 1
    assert len(env.woop.posts) == 2


def test_a_first_send_that_did_go_out_is_found_not_sent_again(env, monkeypatch):
    from publish import woopsocial as ws

    cid = env.clip(0)
    real = ws.WoopSocialClient.create_post

    def made_then_lost(self, body):
        real(self, body)
        raise ws._classify(*BUSY, "")

    monkeypatch.setattr(ws.WoopSocialClient, "create_post", made_then_lost)
    env.publish([cid])
    assert env.row(cid)["state"] == "failed"
    monkeypatch.setattr(ws.WoopSocialClient, "create_post", real)
    publish_retry.run_due(env.db, env.data_dir, now=_later(hours=1))
    assert len(env.woop.posts) == 1
    assert env.row(cid)["state"] == "queued" and env.row(cid)["request_id"]


def test_a_first_send_for_a_later_slot_is_retried_into_that_slot(env, monkeypatch):
    cid = env.clip(0)
    when = _later(days=3).isoformat(timespec="seconds")
    _fail_create(env, monkeypatch)
    env.publish([cid], start_at=when)
    publish_retry.run_due(env.db, env.data_dir, now=_later(hours=1))
    (post,) = env.woop.posts.values()
    assert _at(post["schedule"]["scheduledFor"]) == _at(when)


def test_a_timeout_after_the_upload_is_settled_never_sent_blind(env, monkeypatch):
    from publish import woopsocial as ws

    def lost(self, body):
        error = ws.WoopSocialError("WoopSocial did not respond in time.")
        error.retryable = True
        raise error

    cid = env.clip(0)
    monkeypatch.setattr(ws.WoopSocialClient, "create_post", lost)
    out = env.publish([cid])
    assert "checking whether it went out" in out["waiting"][0]["reason"]
    row = env.row(cid)
    assert row["state"] == "sending" and row["media_id"] and not row["retry_at"]
    woop.reconcile_sending(env.db, env.data_dir, older_than=-5)
    assert env.row(cid)["state"] == "failed"
    assert publish_retry.run_due(env.db, env.data_dir, now=_later(days=1)) == []


def test_what_only_a_person_can_fix_is_still_said_at_once(env, monkeypatch):
    from publish import woopsocial as ws

    def refused(self, body):
        raise ws.WoopSocialError("A Pinterest board is required.")

    cid = env.clip(0)
    monkeypatch.setattr(ws.WoopSocialClient, "create_post", refused)
    out = env.publish([cid])
    assert out["waiting"] == [] and out["skipped"][0]["reason"] == "A Pinterest board is required."
    assert env.row(cid) is None


def test_a_watched_clip_is_not_left_to_two_senders(env, monkeypatch):
    cid = env.clip(0, video="watched1")
    env.db.conn.execute(
        "INSERT INTO watch_items (watch_id, video_id, created_at, updated_at) "
        "VALUES (1, 'watched1', '2026-12-18T00:00:00', '2026-12-18T00:00:00')")
    env.db.conn.commit()
    _fail_create(env, monkeypatch)
    env.publish([cid])
    # The watch sends "failed" rows again without looking: it must not see one.
    assert env.row(cid)["state"] == "sending"


# ---- F2: posts sent right away keep their row and link ---------------------------


def test_a_post_sent_right_away_stays_with_its_link(client, env):
    cid = env.clip(0)
    env.publish([cid])
    assert env.row(cid)["scheduled_for"] == ""
    env.woop.set_status(env.row(cid)["request_id"], "PUBLISHED")
    publish_sync.sync(env.db, env.data_dir)
    (p,) = _schedule(client)
    assert p["state"] == "published" and p["post_url"]
    assert abs(_at(p["sent_at"]) - _later()) < timedelta(minutes=5)


def test_a_repost_keeps_the_earlier_post_and_its_link(client, env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    first = env.row(cid)["request_id"]
    env.woop.set_status(first, "PUBLISHED", url="https://example.invalid/first")
    publish_sync.sync(env.db, env.data_dir)
    slot = env.row(cid)["scheduled_for"]
    env.publish([cid], once=False, per_day=5)
    shown = {p["request_id"]: p for p in _schedule(client)}
    assert len(shown) == 2
    assert shown[first]["state"] == "published"
    assert shown[first]["post_url"] == "https://example.invalid/first"
    assert shown[first]["title"] == "Clip hook 0"
    # And it still counts as one of today's posts when it went out today.
    if _at(slot).date() == _later().date():
        assert slot in woop.committed_times(env.db)


def test_a_long_history_never_pushes_a_waiting_post_out(env):
    for i in range(12):
        cid = env.clip(i)
        env.db.record_clip_publish(cid, "youtube", {
            "provider": "woopsocial", "state": "published", "request_id": f"old{i}",
            "scheduled_for": f"2026-01-{i + 1:02d}T10:00:00Z"})
    waiting = env.clip(50)
    env.publish([waiting], per_day=5)
    got = woop.upcoming(env.db, limit=5, every_state=True)
    assert len(got) == 5
    assert got[-1]["clip_id"] == waiting
    assert [p["request_id"] for p in got[:-1]] == ["old8", "old9", "old10", "old11"]


# ---- F3 and spacing on Upload-Post -------------------------------------------------


def _up_batch(client, ids, **extra):
    r = client.post("/uploadpost/batch", json={
        "clip_ids": ids, "platforms": ["youtube"], "per_day": 2, "gap_hours": 1, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_failed_uploadpost_post_says_so_and_can_be_tried_again(client, env):
    cid = env.clip(0)
    client.post("/uploadpost/batch", json={"clip_ids": [cid], "platforms": ["youtube"]})
    rid = env.row(cid)["request_id"]
    env.up.run(rid, "failed")
    publish_sync.sync(env.db, env.data_dir)
    (p,) = _schedule(client)
    assert p["state"] == "failed" and p["error"] == "Failed on Upload-Post, which gave no reason."
    uploads = len(env.up.uploads)
    got = client.post("/publish/retry", json={"clip_id": cid, "platforms": ["youtube"]}).json()
    assert got["results"][0]["sent"] is True
    assert len(env.up.uploads) == uploads, "their retry uses the clip they have"
    assert env.row(cid)["state"] in ("queued", "processing")
    env.up.run(rid)
    publish_sync.sync(env.db, env.data_dir)
    assert env.row(cid)["state"] == "published"
    assert client.post("/publish/retry", json={"clip_id": cid}).status_code == 400


def test_uploadpost_keeps_the_days_plan_across_batches_and_reuses_a_freed_slot(client, env):
    ids = [env.clip(i) for i in range(5)]
    _up_batch(client, ids[:2])
    _up_batch(client, ids[2:4])
    at = [_at(env.row(c)["scheduled_for"]) for c in ids[:4]]
    assert len(set(at)) == 4
    assert min(b - a for a, b in zip(sorted(at), sorted(at)[1:], strict=False)) >= timedelta(hours=1)
    days = [t.date() for t in at]
    assert max(days.count(d) for d in days) <= 2
    # The clips of one day are the hours apart that were chosen.
    assert any(b - a == timedelta(hours=1) for a, b in zip(sorted(at), sorted(at)[1:], strict=False))
    env.up.cancel(env.row(ids[1])["job_id"])
    publish_sync.sync(env.db, env.data_dir)
    assert env.row(ids[1])["state"] == "removed"
    want = client.get("/publish/slots", params={"provider": "upload_post", "count": 1,
                                                "per_day": 2, "gap_hours": 1}).json()
    _up_batch(client, ids[4:])
    got = _at(env.row(ids[4])["scheduled_for"])
    assert got < max(at) and got.date() == at[1].date()
    assert abs(got - _at(want["times"][0])) < timedelta(seconds=5)
    assert want["queued"] == 3


def test_uploadpost_refuses_a_plan_that_does_not_fit_before_sending(client, env):
    r = client.post("/uploadpost/batch", json={
        "clip_ids": [env.clip(0)], "platforms": ["youtube"], "per_day": 6, "gap_hours": 6})
    assert r.status_code == 400 and "does not fit in a day" in r.json()["detail"]
    assert env.up.uploads == []


def test_an_uploadpost_row_does_not_carry_the_earlier_woopsocial_copy(client, env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    env.woop.set_status(env.row(cid)["request_id"], "PUBLISHED")
    publish_sync.sync(env.db, env.data_dir)
    env.db.conn.execute("UPDATE woopsocial_media SET freed_at = '2026-12-19T10:00:00'")
    env.db.conn.commit()
    client.post("/uploadpost/batch", json={"clip_ids": [cid], "platforms": ["youtube"]})
    freed = {p["provider"]: p["freed"] for p in _schedule(client)}
    assert freed == {"upload_post": False, "woopsocial": True}
    assert env.row(cid)["media_id"] == ""


# ---- the rest ------------------------------------------------------------------------


def test_the_status_check_starts_the_automatic_retry_too(env):
    """The three-minute check often hears of a failure before the sync does."""
    cid = env.clip(0)
    env.publish([cid])
    env.woop.set_status(env.row(cid)["request_id"], "FAILED", error="platform server error")
    woop.refresh_in_flight(env.db, env.data_dir)
    assert env.row(cid)["state"] == "failed"
    assert env.row(cid)["error_kind"] == "transient" and env.row(cid)["retry_at"]


@pytest.mark.parametrize("how", ["sync", "refresh"])
def test_one_of_two_channels_failing_says_which(tmp_path, env2, how):
    cid = env2.clip(0)
    env2.publish([cid])
    post = env2.row(cid)["request_id"]
    env2.woop.set_status(post, "PUBLISHED", account_id="acct1")
    env2.woop.set_status(post, "FAILED", account_id="acct2", error="upload limit reached")
    if how == "sync":
        publish_sync.sync(env2.db, env2.data_dir)
    else:
        woop.refresh_in_flight(env2.db, env2.data_dir)
    names = {a["id"]: a["username"] for a in env2.woop.accounts}
    (p,) = _schedule(_client(tmp_path, env2))
    assert p["account_label"] == f"Posted on @{names['acct1']}, failed on @{names['acct2']}"
    assert p["post_url"] and p["error"] == "upload limit reached"
    # Try again goes to the failed channel only, and the posted one keeps its link.
    publish_retry.retry_clip(env2.db, env2.data_dir, cid)
    newest = env2.woop.posts[env2.row(cid)["request_id"]]
    assert [c["socialAccountId"] for c in newest["socialAccountPosts"]] == ["acct2"]
    past = [x for x in _schedule(_client(tmp_path, env2)) if x["request_id"] == post]
    assert past[0]["state"] == "published" and past[0]["account_label"] == names["acct1"]


def test_a_discord_link_still_follows_a_post_that_goes_out_on_the_retry(env, monkeypatch):
    from campaigns import post_links

    cid = env.clip(0)
    env.db.record_clip_publish(cid, "youtube", {"provider": "woopsocial", "state": "failed",
                                                "retry_at": "2030-01-01T00:00:00Z"})
    env.db.set_flag(post_links.PENDING_PREFIX + "1:woopsocial:1",
json.dumps({"destination_id": 1, "clip_id": cid, "provider": "woopsocial",
                                "title": "", "video_id": "vid1", "start_s": 0, "end_s": 8,
                                "before": {"youtube": None}}))
    monkeypatch.setattr(env.db, "get_destination", lambda _id: {"id": 1})
    post_links.recover(env.db)
    assert env.db.get_flag(post_links.PENDING_PREFIX + "1:woopsocial:1")


def test_the_activity_feed_can_read_back_what_it_missed(client, env):
    from server.events import broadcaster

    before = len(broadcaster.recent())
    broadcaster.publish({"type": "publish_space", "reason": "button", "freed": [], "message": "x"})
    broadcaster.publish({"type": "queue"})
    got = client.get("/publish/activity").json()["events"]
    assert len(got) == min(before + 1, 50)
    assert got[-1]["type"] == "publish_space" and got[-1]["event_id"] and got[-1]["at"]


def test_still_waiting_refuses_a_second_publish_of_a_kept_clip(env):
    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    env.publish([cid])
    out = env.publish([cid])
    assert out["waiting"] == [] and "already has a post waiting" in out["skipped"][0]["reason"]
    assert posts.still_waiting(env.db, cid, ["youtube"])
