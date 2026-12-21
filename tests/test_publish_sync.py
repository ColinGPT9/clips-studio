"""The schedule in the app matches what is really on WoopSocial and Upload-Post (#248).

Everything here runs against stand-ins on 127.0.0.1 built from the services'
public docs, never the real services.
"""

from datetime import datetime, timedelta, timezone

import pytest
from fakes.publish_env import close_env, make_env

from server import publish_sync
from server import woopsocial_service as woop


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch)
    yield e
    close_env(e)


@pytest.fixture
def env2(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch, youtube_accounts=2, profiles=("clips-kitty", "second"))
    yield e
    close_env(e)


def _post_id(env, clip_id, platform="youtube"):
    return env.row(clip_id, platform)["request_id"]


def test_a_post_deleted_on_woopsocial_leaves_the_schedule_and_frees_its_slot(env):
    ids = [env.clip(i) for i in range(3)]
    # Three a day from a fixed start: the day is full, so a fourth clip only
    # fits that day if a slot is freed. A fixed start keeps both batches on
    # the same grid, whatever second each one runs in.
    start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(
        hour=12, minute=0, second=0, microsecond=0).isoformat()
    env.publish(ids, per_day=3, gap_hours=0.25, start_at=start)
    before = woop.committed_times(env.db)
    assert len(before) == 3
    env.woop.delete_post(_post_id(env, ids[1]))

    out = publish_sync.sync(env.db, env.data_dir, provider="woopsocial")

    assert out["removed"] == 1
    assert env.row(ids[1])["state"] == "removed"
    assert env.row(ids[1])["error"] == "Removed on WoopSocial."
    shown = {p["clip_id"] for p in woop.upcoming(env.db, every_state=True)}
    assert ids[1] not in shown and ids[0] in shown
    after = woop.committed_times(env.db)
    assert len(after) == 2
    # The next batch takes the freed place on the same day, not the next.
    new = env.clip(9)
    env.publish([new], per_day=3, gap_hours=0.25, start_at=start)

    def at(text):
        return datetime.fromisoformat(text.replace("Z", "+00:00"))

    assert at(env.row(new)["scheduled_for"]).date() == at(env.row(ids[0])["scheduled_for"]).date()
    # The clip itself is still in the library with its file.
    clip = env.db.get_clip(ids[1])
    assert clip is not None


def test_only_get_requests_reach_the_service_during_a_sync(env):
    ids = [env.clip(i) for i in range(2)]
    env.publish(ids, per_day=5)
    env.woop.delete_post(_post_id(env, ids[0]))
    env.woop.log.clear()
    env.up.log.clear()
    publish_sync.sync(env.db, env.data_dir)
    assert env.woop.log and all(r[0] == "GET" for r in env.woop.log)
    assert all(r[0] == "GET" for r in env.up.log)


def test_a_time_moved_there_shows_here_and_moves_the_daily_plan(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    new_time = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0)
    new_text = new_time.isoformat().replace("+00:00", "Z")
    env.woop.move(_post_id(env, cid), new_text)
    out = publish_sync.sync(env.db, env.data_dir)
    assert out["time_changed"] == 1
    assert env.row(cid)["scheduled_for"] == new_text
    assert new_text in woop.committed_times(env.db)


def _in_days(days: int) -> str:
    when = (datetime.now(timezone.utc) + timedelta(days=days)).replace(microsecond=0)
    return when.isoformat().replace("+00:00", "Z")


def test_a_post_to_every_channel_moved_there_shows_its_new_time(env2):
    # Two YouTube channels and "All YouTube accounts", which is the default:
    # the row used to keep its old time and the window said "Up to date."
    cid = env2.clip(0)
    env2.publish([cid], platforms=("youtube", "tiktok"), per_day=5)
    new_text = _in_days(3)
    env2.woop.move(_post_id(env2, cid), new_text)

    out = publish_sync.sync(env2.db, env2.data_dir, provider="woopsocial")

    assert out["time_changed"] == 2
    assert env2.row(cid, "youtube")["scheduled_for"] == new_text
    assert env2.row(cid, "tiktok")["scheduled_for"] == new_text
    assert woop.committed_times(env2.db) == [new_text]
    again = publish_sync.sync(env2.db, env2.data_dir, provider="woopsocial")
    assert again["time_changed"] == 0 and again["changed"] == 0


def test_one_channel_moved_on_its_own_shows_the_next_one_to_go_out(env2):
    cid = env2.clip(0)
    env2.publish([cid], per_day=5)
    first, second = (a["id"] for a in env2.woop.accounts if a["platform"] == "YOUTUBE")
    planned, sooner, later = env2.row(cid)["scheduled_for"], _in_days(2), _in_days(6)
    env2.woop.move(_post_id(env2, cid), _in_days(4))
    env2.woop.move(_post_id(env2, cid), later, account_id=first)
    env2.woop.move(_post_id(env2, cid), sooner, account_id=second)
    assert planned not in (sooner, later)

    publish_sync.sync(env2.db, env2.data_dir, provider="woopsocial")
    assert env2.row(cid)["scheduled_for"] == sooner

    # That one is out: the row now waits for the other channel's time.
    env2.woop.set_status(_post_id(env2, cid), "PUBLISHED", account_id=second)
    publish_sync.sync(env2.db, env2.data_dir, provider="woopsocial")
    assert env2.row(cid)["state"] == "queued"
    assert env2.row(cid)["scheduled_for"] == later


def test_a_time_that_cannot_be_read_never_replaces_the_planned_one(env2):
    cid = env2.clip(0)
    env2.publish([cid], per_day=5)
    planned = env2.row(cid)["scheduled_for"]
    env2.woop.move(_post_id(env2, cid), "soon")
    out = publish_sync.sync(env2.db, env2.data_dir, provider="woopsocial")
    assert out["time_changed"] == 0 and env2.row(cid)["scheduled_for"] == planned


def test_published_shows_the_link_and_failed_shows_a_reason(env):
    a, b = env.clip(0), env.clip(1)
    env.publish([a, b], per_day=5)
    env.woop.set_status(_post_id(env, a), "PUBLISHED", url="https://example.invalid/live")
    env.woop.set_status(_post_id(env, b), "FAILED", error="social account disconnected, reconnect it")
    out = publish_sync.sync(env.db, env.data_dir)
    assert out["published"] == 1 and out["failed"] == 1
    assert env.row(a)["state"] == "published"
    assert env.row(a)["post_url"] == "https://example.invalid/live"
    assert env.row(b)["state"] == "failed"
    assert "disconnected" in env.row(b)["error"]
    assert env.row(b)["error_kind"] == "needs_person"
    assert env.row(b)["retry_at"] == ""   # only a person fixes this one


def test_a_post_twenty_days_old_still_queued_is_settled(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    old = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
    env.db.record_clip_publish(cid, "youtube", {"scheduled_for": old})
    env.woop.delete_post(_post_id(env, cid))
    publish_sync.sync(env.db, env.data_dir)
    assert env.row(cid)["state"] == "removed"


def test_a_not_yet_due_post_deleted_days_early_is_noticed(env):
    cid = env.clip(0)
    env.publish([cid], start_at=(datetime.now(timezone.utc) + timedelta(days=5)).isoformat(),
                every_hours=1)
    env.woop.delete_post(_post_id(env, cid))
    # The old due-only refresh never asks about it ...
    assert _post_id(env, cid) not in woop.due_in_flight(env.db)
    # ... the sync does.
    publish_sync.sync(env.db, env.data_dir)
    assert env.row(cid)["state"] == "removed"


def test_every_post_deleted_on_the_site_is_removed_here(env):
    # Clearing the whole queue on the site (for example to make room) is
    # followed like any other delete: the key is confirmed in the same pass.
    ids = [env.clip(i) for i in range(3)]
    env.publish(ids, per_day=5)
    for cid in ids:
        env.woop.delete_post(_post_id(env, cid))
    out = publish_sync.sync(env.db, env.data_dir)
    assert out["removed"] == 3
    assert not out["notes"]
    assert {env.row(c)["state"] for c in ids} == {"removed"}
    # The clips stay in the library.
    assert all(env.db.get_clip(c) is not None for c in ids)


def test_after_a_key_change_old_posts_are_not_removed(env):
    ids = [env.clip(i) for i in range(3)]
    env.publish(ids, per_day=5)
    for cid in ids:
        env.woop.delete_post(_post_id(env, cid))
    # The new key can't see the remembered project: social-accounts refuses.
    env.woop.fail_next = [(404, {"code": "PROJECT_NOT_FOUND", "message": "no such project"})]
    out = publish_sync.sync(env.db, env.data_dir)
    assert out["removed"] == 0
    assert {env.row(c)["state"] for c in ids} == {"queued"}


def test_paging_past_fifty_ids_and_across_cursors(env):
    env.woop.page_size = 7
    ids = [env.clip(i, size=200) for i in range(55)]
    env.publish(ids, per_day=50, gap_hours=0.25)
    for cid in ids[::2]:
        env.woop.set_status(_post_id(env, cid), "PUBLISHED")
    out = publish_sync.sync(env.db, env.data_dir)
    assert out["published"] == len(ids[::2])
    # No post needed its own GET: the paged list covered every one.
    assert not env.woop.requests("GET", "/posts/")


def test_one_child_deleted_removes_only_that_row(env2):
    cid = env2.clip(0)
    accts = [a["id"] for a in env2.woop.accounts if a["platform"] == "YOUTUBE"]
    env2.publish([cid], platforms=("youtube", "tiktok"), per_day=5)
    env2.woop.delete_child(_post_id(env2, cid), "acct3")   # the TikTok account
    publish_sync.sync(env2.db, env2.data_dir, provider="woopsocial")
    assert env2.row(cid, "tiktok")["state"] == "removed"
    assert env2.row(cid, "youtube")["state"] == "queued"
    assert env2.row(cid, "youtube")["account_label"] == "2 accounts"
    assert set(env2.row(cid, "youtube")["account_id"].split(",")) == set(accts)


def test_old_routes_still_answer(tmp_path, monkeypatch):
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core.state import StateDB
    from server import publish_api, woopsocial_api

    e = make_env(tmp_path, monkeypatch)
    try:
        cid = e.clip(0)
        e.publish([cid], per_day=5)
        e.db.close()
        app = FastAPI()
        opener = lambda: StateDB(tmp_path / "state.db")   # noqa: E731
        woopsocial_api.install(app, config={}, db=opener, data_dir=e.data_dir)
        publish_api.install(app, db=opener, data_dir=e.data_dir)
        c = TestClient(app, base_url="http://127.0.0.1")
        got = c.get("/woopsocial/schedule").json()["posts"]
        assert [p["clip_id"] for p in got] == [cid]
        assert {"clip_id", "platform", "state", "scheduled_for", "post_url", "error", "title"} <= set(got[0])
        r = c.post("/woopsocial/refresh").json()
        assert {"checked", "updated", "still_waiting", "failed"} <= set(r)
        e.woop.delete_post(got[0]["request_id"])
        assert c.post("/publish/sync", json={}).json()["removed"] == 1
        assert c.get("/publish/schedule").json()["posts"] == []
    finally:
        e.db = StateDB(tmp_path / "state.db")
        close_env(e)


# ---- Upload-Post ---------------------------------------------------------------


def _up_client(tmp_path, env):
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core.state import StateDB
    from server import publish_api, uploadpost_api

    app = FastAPI()
    opener = lambda: StateDB(tmp_path / "state.db")   # noqa: E731
    uploadpost_api.install(app, config={}, db=opener, data_dir=env.data_dir)
    publish_api.install(app, db=opener, data_dir=env.data_dir)
    return TestClient(app, base_url="http://127.0.0.1")


def _later(days=2):
    return (datetime.now(timezone.utc) + timedelta(days=days)).replace(microsecond=0).isoformat()


def test_uploadpost_scheduled_send_keeps_job_and_our_request_id(tmp_path, env):
    c = _up_client(tmp_path, env)
    cid = env.clip(0)
    r = c.post(f"/uploadpost/clips/{cid}/publish",
               json={"platforms": ["youtube"], "title": "T", "scheduled_date": _later()})
    assert r.status_code == 200, r.text
    row = env.row(cid)
    assert row["job_id"].startswith("job")
    assert row["request_id"].startswith("ck-")
    fields = dict(env.up.uploads[-1]["fields"])
    assert fields["request_id"] == row["request_id"] == fields["external_id"]
    assert row["account_id"] == "clips-kitty"


def test_uploadpost_cancelled_job_is_removed_and_moved_time_shows(tmp_path, env):
    c = _up_client(tmp_path, env)
    a, b = env.clip(0), env.clip(1)
    for cid in (a, b):
        c.post(f"/uploadpost/clips/{cid}/publish",
               json={"platforms": ["youtube"], "title": "T", "scheduled_date": _later()})
    env.up.cancel(env.row(a)["job_id"])
    moved = _later(4)
    env.up.move(env.row(b)["job_id"], moved)
    out = publish_sync.sync(env.db, env.data_dir, provider="upload_post")
    assert env.row(a)["state"] == "removed"
    assert env.row(a)["error"] == "Removed on Upload-Post."
    assert env.row(b)["scheduled_for"] == moved
    assert out["removed"] == 1 and out["time_changed"] == 1
    assert all(m == "GET" for m, _p, _q in env.up.log if _p != "/api/upload")


def test_uploadpost_a_job_that_ran_early_is_published_not_removed(tmp_path, env):
    c = _up_client(tmp_path, env)
    cid = env.clip(0)
    c.post(f"/uploadpost/clips/{cid}/publish",
           json={"platforms": ["youtube"], "title": "T", "scheduled_date": _later()})
    env.up.run(env.row(cid)["job_id"])   # gone from the schedule, status completed
    publish_sync.sync(env.db, env.data_dir, provider="upload_post")
    assert env.row(cid)["state"] == "published"


def test_uploadpost_due_rows_use_status(tmp_path, env):
    c = _up_client(tmp_path, env)
    cid = env.clip(0)
    c.post(f"/uploadpost/clips/{cid}/publish", json={"platforms": ["youtube"], "title": "T"})
    env.up.run(env.row(cid)["request_id"])
    publish_sync.sync(env.db, env.data_dir, provider="upload_post")
    assert env.row(cid)["state"] == "published"
    assert env.up.requests("GET", "/api/uploadposts/status")


def test_uploadpost_unknown_profile_is_refused_before_any_upload(tmp_path, env):
    c = _up_client(tmp_path, env)
    cid = env.clip(0)
    r = c.post(f"/uploadpost/clips/{cid}/publish",
               json={"platforms": ["youtube"], "title": "T", "profile": "typo-name"})
    assert r.status_code == 400
    assert "no Upload-Post profile called typo-name" in r.json()["detail"]
    assert not env.up.requests("POST", "/api/upload")


def test_uploadpost_a_chosen_profile_is_where_it_goes(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch, profiles=("clips-kitty", "second"))
    try:
        c = _up_client(tmp_path, e)
        cid = e.clip(0)
        r = c.post(f"/uploadpost/clips/{cid}/publish",
                   json={"platforms": ["youtube"], "title": "T", "profile": "second",
                         "remember_profile": True})
        assert r.status_code == 200, r.text
        assert dict(e.up.uploads[-1]["fields"])["user"] == "second"
        assert e.row(cid)["account_label"] == "second"
        from server import uploadpost_service

        assert uploadpost_service.load_settings(e.db)["profile"] == "second"
    finally:
        close_env(e)


def test_the_test_override_only_takes_this_computer(monkeypatch):
    monkeypatch.setenv(woop.TEST_URL_ENV, "http://example.com/v1")
    monkeypatch.setattr(woop, "load_key", lambda _d: "k")
    client = woop.make_client("unused")
    assert client.base_url == "https://api.woopsocial.com/v1"
    monkeypatch.setenv(woop.TEST_URL_ENV, "http://127.0.0.1:9/v1")
    assert woop.make_client("unused").base_url == "http://127.0.0.1:9/v1"
    monkeypatch.setenv(woop.TEST_URL_ENV, "http://127.0.0.1.example.com/v1")
    assert woop.make_client("unused").base_url == "https://api.woopsocial.com/v1"


def test_uploadpost_every_job_cancelled_is_removed_here(tmp_path, env):
    c = _up_client(tmp_path, env)
    ids = [env.clip(i) for i in range(3)]
    for cid in ids:
        c.post(f"/uploadpost/clips/{cid}/publish",
               json={"platforms": ["youtube"], "title": "T", "scheduled_date": _later()})
    for cid in ids:
        env.up.cancel(env.row(cid)["job_id"])
    out = publish_sync.sync(env.db, env.data_dir, provider="upload_post")
    assert out["removed"] == 3 and not out["notes"]
    assert {env.row(cid)["state"] for cid in ids} == {"removed"}


def test_uploadpost_a_repost_of_the_same_clip_has_its_own_request_id(tmp_path, env):
    c = _up_client(tmp_path, env)
    cid = env.clip(0)
    c.post(f"/uploadpost/clips/{cid}/publish", json={"platforms": ["youtube"], "title": "T"})
    first = env.row(cid)["request_id"]
    env.up.run(first)
    publish_sync.sync(env.db, env.data_dir, provider="upload_post")
    assert env.row(cid)["state"] == "published"
    c.post(f"/uploadpost/clips/{cid}/publish", json={"platforms": ["youtube"], "title": "T"})
    second = env.row(cid)["request_id"]
    assert second and second != first
    keys = [u["headers"].get("Idempotency-Key") for u in env.up.uploads]
    fields = [dict(u["fields"]) for u in env.up.uploads]
    assert fields[0]["request_id"] != fields[1]["request_id"]
    assert fields[0]["external_id"] != fields[1]["external_id"]
    assert all(keys) and len(set(keys)) == len(keys)
    # The new post is followed as its own, not as the old upload.
    assert env.row(cid)["state"] == "queued"
