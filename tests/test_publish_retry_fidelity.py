"""A retry is the same post: same words, title and options, same accounts,
and the same upload when the first try left one behind (#347, #359).

Against stand-ins on 127.0.0.1 built from the services' public docs, never
the real services.
"""

from datetime import datetime, timedelta, timezone

import pytest
from fakes.publish_env import close_env, make_env

from publish import uploadpost as up_mod
from publish import woopsocial as w
from publish.errors import StorageFull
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


def _later(hours):
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def _kids(env):
    return [[c["socialAccountId"] for c in p["socialAccountPosts"]] for p in env.woop.posts.values()]


def _bodies(monkeypatch):
    seen: list[dict] = []
    real = w.WoopSocialClient.create_post

    def spy(self, body):
        seen.append(body)
        return real(self, body)

    monkeypatch.setattr(w.WoopSocialClient, "create_post", spy)
    return seen


# ---- which accounts --------------------------------------------------------------


def test_a_send_that_failed_before_its_post_retries_to_the_chosen_account_only(env2, monkeypatch):
    cid = env2.clip(0)
    real = w.WoopSocialClient.upload_media
    calls = {"n": 0}

    def flaky(self, *a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise w.WoopSocialError("WoopSocial had a server error.")
        return real(self, *a, **k)

    monkeypatch.setattr(w.WoopSocialClient, "upload_media", flaky)
    env2.publish([cid], once=True, accounts={"youtube": "acct2"})
    row = env2.row(cid)
    assert row["state"] == "failed" and row["retry_at"]
    publish_retry.run_due(env2.db, env2.data_dir, now=_later(1))
    assert _kids(env2) == [["acct2"]]


def test_a_send_waiting_for_room_goes_to_the_chosen_account_only(env2):
    # A watched channel set to post to channel2; WoopSocial is full; room opens.
    cid = env2.clip(0, size=5000)
    env2.woop.fill(1000)
    env2.publish([cid], once=True, accounts={"youtube": "acct2"})
    assert env2.row(cid)["state"] == "waiting_space"
    env2.woop.fill(10**9)
    publish_retry.run_due(env2.db, env2.data_dir, now=_later(1))
    assert _kids(env2) == [["acct2"]]
    assert env2.row(cid)["state"] == "queued"


def test_try_again_on_a_waiting_row_keeps_the_chosen_account(env2):
    cid = env2.clip(0, size=5000)
    env2.woop.fill(1000)
    env2.publish([cid], once=True, accounts={"youtube": "acct2"})
    env2.woop.fill(10**9)
    publish_retry.retry_row(env2.db, env2.data_dir, env2.row(cid), by_person=True)
    assert _kids(env2) == [["acct2"]]


# ---- what it says ------------------------------------------------------------------


def test_a_retry_sends_the_same_words_title_and_privacy(tmp_path, env, monkeypatch):
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core.state import StateDB
    from server import woopsocial_api

    bodies = _bodies(monkeypatch)
    app = FastAPI()
    woopsocial_api.install(app, config={}, db=lambda: StateDB(tmp_path / "state.db"),
                           data_dir=env.data_dir)
    c = TestClient(app, base_url="http://127.0.0.1")
    cid = env.clip(0)
    r = c.post(f"/woopsocial/clips/{cid}/publish", json={
        "platforms": ["youtube"], "title": "My own title", "description": "My own words",
        "overrides": {"youtube": {"privacy": "unlisted"}}})
    assert r.status_code == 200, r.text
    env.woop.set_status(env.row(cid)["request_id"], "FAILED", error="WoopSocial had a server error.")
    publish_sync.sync_woopsocial(env.db, env.data_dir)
    out = publish_retry.run_due(env.db, env.data_dir, now=_later(1))
    assert out and out[0]["sent"]
    assert len(bodies) == 2
    first, retry = bodies
    assert retry["content"][0]["text"] == first["content"][0]["text"]
    assert retry["content"][0]["text"].startswith("My own words")
    assert retry["socialAccounts"][0]["title"] == "My own title"
    assert retry["socialAccounts"][0]["privacy"] == "unlisted"


def test_a_watched_send_waiting_for_room_keeps_its_footer_tags_and_options(env, monkeypatch):
    bodies = _bodies(monkeypatch)
    cid = env.clip(0, size=5000)
    env.woop.fill(1000)
    env.publish([cid], once=True, footer="Watch the full stream", lead_hashtags=["creator"],
                overrides={"youtube": {"privacy": "private"}})
    assert env.row(cid)["state"] == "waiting_space"
    env.woop.fill(10**9)
    publish_retry.run_due(env.db, env.data_dir, now=_later(1))
    assert len(bodies) == 1
    text = bodies[0]["content"][0]["text"]
    assert "Watch the full stream" in text and "#creator" in text
    assert bodies[0]["socialAccounts"][0]["privacy"] == "private"


def test_a_row_without_what_it_said_is_not_sent_again_by_itself(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    # As an older app wrote it: no send_spec.
    env.db.record_clip_publish(cid, "youtube", {"send_spec": ""})
    env.woop.set_status(env.row(cid)["request_id"], "FAILED", error="WoopSocial had a server error.")
    publish_sync.sync(env.db, env.data_dir)
    before = len(env.woop.posts)
    out = publish_retry.run_due(env.db, env.data_dir, now=_later(1))
    assert out and not out[0]["sent"]
    assert len(env.woop.posts) == before
    assert env.row(cid)["retry_at"] == ""


def test_try_again_on_an_old_row_keeps_its_caption_and_privacy(env, monkeypatch):
    bodies = _bodies(monkeypatch)
    cid = env.clip(0)
    env.publish([cid], per_day=5, overrides={"youtube": {"privacy": "unlisted"}})
    env.db.record_clip_publish(cid, "youtube", {"send_spec": "", "caption": "Words then"})
    env.woop.set_status(env.row(cid)["request_id"], "FAILED", error="social account disconnected")
    publish_sync.sync(env.db, env.data_dir)
    out = publish_retry.retry_row(env.db, env.data_dir, env.row(cid), by_person=True)
    assert out["sent"]
    assert bodies[-1]["content"][0]["text"] == "Words then"
    assert bodies[-1]["socialAccounts"][0]["privacy"] == "unlisted"


# ---- the upload a failed try left behind -------------------------------------------


def test_a_post_refused_after_its_upload_reuses_that_upload_next_time(env, monkeypatch):
    cid = env.clip(0, size=3000)

    def always_full(self, body):
        raise StorageFull("There is no room left on WoopSocial for this clip.")

    real = w.WoopSocialClient.create_post
    monkeypatch.setattr(w.WoopSocialClient, "create_post", always_full)
    env.publish([cid], once=True)
    for h in (1, 2, 3):
        publish_retry.run_due(env.db, env.data_dir, now=_later(h))
    assert len(env.woop.media) == 1   # one upload, used again on every try
    ledger = env.ledger()
    assert [r["media_id"] for r in ledger] == list(env.woop.media)
    assert ledger[0]["post_id"] == ""
    # Room opens: the post goes out with that same upload.
    monkeypatch.setattr(w.WoopSocialClient, "create_post", real)
    publish_retry.run_due(env.db, env.data_dir, now=_later(4))
    assert env.row(cid)["state"] == "queued"
    assert len(env.woop.media) == 1
    used = {m["mediaId"] for p in env.woop.posts.values() for c in p["content"] for m in c["media"]}
    assert used == set(env.woop.media)
    assert env.ledger()[0]["post_id"] == env.row(cid)["request_id"]


def test_a_kept_upload_deleted_on_woopsocial_is_uploaded_afresh(env, monkeypatch):
    cid = env.clip(0, size=3000)
    real = w.WoopSocialClient.create_post
    calls = {"n": 0}

    def refuse_once(self, body):
        calls["n"] += 1
        if calls["n"] == 1:
            raise w.WoopSocialError("WoopSocial rejected the request. title too long")
        return real(self, body)

    monkeypatch.setattr(w.WoopSocialClient, "create_post", refuse_once)
    env.publish([cid], once=True)
    kept = list(env.woop.media)
    assert len(kept) == 1
    env.woop.media.clear()   # the person deleted it on WoopSocial's site
    out = env.publish([cid], per_day=5)   # a person's Publish
    assert [s["clip_id"] for s in out["started"]] == [cid]
    assert len(env.woop.media) == 1 and list(env.woop.media) != kept


# ---- old failures and Upload-Post ---------------------------------------------------


def test_a_weeks_old_failure_first_seen_after_the_update_is_not_sent_by_itself(env):
    cid = env.clip(0)
    env.publish([cid], start_at=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat())
    pid = env.row(cid)["request_id"]
    old = (datetime.now(timezone.utc) - timedelta(days=21)).isoformat()
    env.db.record_clip_publish(cid, "youtube", {"scheduled_for": old, "created_at": old})
    env.woop.set_status(pid, "FAILED", error="organization posting restricted: org 1 has published 5 "
                        "YOUTUBE posts in the past 24 hours, limit is 5")
    publish_sync.sync_woopsocial(env.db, env.data_dir)
    row = env.row(cid)
    assert row["state"] == "failed" and row["error_kind"] == "daily_limit"
    assert row["retry_at"] == ""
    publish_retry.run_due(env.db, env.data_dir, now=_later(1))
    assert len(env.woop.posts) == 1


def test_uploadpost_two_failed_platforms_of_one_request_get_one_retry(tmp_path, env, monkeypatch):
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core.state import StateDB
    from server import uploadpost_api

    app = FastAPI()
    uploadpost_api.install(app, config={}, db=lambda: StateDB(tmp_path / "state.db"),
                           data_dir=env.data_dir)
    c = TestClient(app, base_url="http://127.0.0.1")
    cid = env.clip(0)
    r = c.post(f"/uploadpost/clips/{cid}/publish", json={"platforms": ["youtube", "tiktok"], "title": "T"})
    assert r.status_code == 200, r.text
    rid = env.row(cid)["request_id"]
    for p in ("youtube", "tiktok"):
        env.up.set_platform(rid, p, "failed")
        env.db.record_clip_publish(cid, p, {"state": "failed", "error": "Upload-Post had a server error."})
        publish_retry.after_failure(env.db, cid, p, "Upload-Post had a server error.")
    calls: list[str] = []

    def slow_retry(self, request_id):
        # Upload-Post retries in the background: right after the call both
        # platforms still read "failed".
        calls.append(request_id)
        return {"success": True, "request_id": request_id}

    monkeypatch.setattr(up_mod.UploadPostClient, "retry", slow_retry)
    publish_retry.run_due(env.db, env.data_dir, now=_later(1))
    assert calls == [rid]
    assert {env.row(cid, p)["retry_at"] for p in ("youtube", "tiktok")} == {""}
