"""Full WoopSocial storage (#347): the app frees only its own copies of posted
clips, and never anything of a clip in Clips Kitty.

Against a stand-in WoopSocial on 127.0.0.1 (their storage-full answer is not
documented, so several plausible shapes are tried). Not tested on WoopSocial.
"""

import ast
from pathlib import Path

import pytest
from fakes.publish_env import close_env, make_env

from publish import woopsocial as ws
from publish.errors import AuthRequired, QuotaExceeded, RateLimited, StorageFull
from server import publish_retry, woopsocial_space
from server import woopsocial_service as woop

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = make_env(tmp_path, monkeypatch)
    yield e
    close_env(e)


def _post(env, cid):
    return env.row(cid)["request_id"]


def _snapshot(env, ids):
    """Everything about a clip in Clips Kitty that must never change."""
    out = {}
    for cid in ids:
        clip = env.db.get_clip(cid)
        f = Path(clip["path"])
        out[cid] = (dict(clip), f.exists(), f.stat().st_size, f.stat().st_mtime_ns,
                    len(env.db.clip_publishes(cid)))
    return out


def _published(env, ids, *, when="2026-12-10T12:00:00Z"):
    for i, cid in enumerate(ids):
        env.woop.set_status(_post(env, cid), "PUBLISHED", completed_at=f"2026-12-1{i}T12:00:00Z")


# ---- recognising a full library -------------------------------------------------


@pytest.mark.parametrize("status,payload", [
    (413, {"message": "storage limit exceeded"}),
    (403, {"message": "Media storage is full (1 GB)"}),
    (402, {"message": "not enough space for this upload"}),
    (422, {"code": "STORAGE_LIMIT_REACHED", "message": "nope"}),
    (507, {"message": "Insufficient storage"}),
    (400, {"error": {"code": "MEDIA_STORAGE_QUOTA", "message": "quota"}}),
])
def test_storage_full_is_recognised(status, payload):
    assert isinstance(ws._classify(status, payload, ""), StorageFull)


@pytest.mark.parametrize("status,payload,kind", [
    (403, {"message": "invalid api key"}, AuthRequired),
    (403, {"message": "you don't have access to this workspace"}, AuthRequired),
    (429, {"message": "server at capacity, limit reached"}, RateLimited),
    (402, {"message": "insufficient credits"}, QuotaExceeded),
    (401, {"message": "storage full"}, AuthRequired),
    # Validation errors that only look like storage words.
    (400, {"message": "title must not exceed 100 characters and cannot be only whitespace"},
     None),
    (400, {"message": "Caption has too many spaces; limit 2200"}, None),
    (400, {"message": "Namespace limit reached"}, None),
])
def test_other_errors_are_not_storage(status, payload, kind):
    got = ws._classify(status, payload, "")
    assert not isinstance(got, StorageFull)
    if kind is not None:
        assert isinstance(got, kind)


# ---- freeing when an upload finds it full ----------------------------------------


def test_full_upload_frees_the_oldest_posted_copies_then_posts(env):
    old = [env.clip(i, size=4000) for i in range(3)]
    env.publish(old, per_day=5)
    _published(env, old)
    keep = _snapshot(env, old)
    env.woop.fill(env.woop.used() + 1000)    # room for nothing new
    new = env.clip(7, size=3000)

    out = env.publish([new], per_day=5)

    assert [s["clip_id"] for s in out["started"]] == [new]
    freed = [r for r in env.ledger() if r["freed_at"]]
    # Oldest published first, and only as much as needed: one 4000-byte copy
    # covers the 3000 asked for.
    assert [r["clip_id"] for r in freed] == [old[0]]
    assert freed[0]["freed_reason"] == "auto"
    assert _snapshot(env, old) == keep
    # The new post references the new upload.
    assert env.row(new)["state"] == "queued"


def test_frees_only_as_much_as_needed(env):
    old = [env.clip(i, size=4000) for i in range(3)]
    env.publish(old, per_day=5)
    _published(env, old)
    freed = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=5000, reason="auto")
    assert freed["count"] == 2
    assert [f["clip_id"] for f in freed["freed"]] == old[:2]


def test_never_frees_media_of_waiting_failed_or_hand_made_posts(env):
    a, b, c, d = (env.clip(i) for i in range(4))
    env.publish([a, b, c, d], per_day=5)
    env.woop.set_status(_post(env, b), "SENDING")
    env.woop.set_status(_post(env, c), "FAILED", error="boom")
    env.woop.set_status(_post(env, d), "PUBLISHED")
    by_hand = env.woop.upload_by_hand()
    media = {r["clip_id"]: r["media_id"] for r in env.ledger()}
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    # Only d, the one published post, loses its WoopSocial copy.
    assert [f["clip_id"] for f in out["freed"]] == [d]
    assert by_hand in env.woop.media
    assert {media[a], media[b], media[c]} <= set(env.woop.media)
    assert media[d] not in env.woop.media
    # A background send still at "sending" in the app holds its media too.
    e = env.clip(5)
    env.publish([e], per_day=5)
    env.woop.set_status(_post(env, e), "PUBLISHED")
    env.db.record_clip_publish(e, "youtube", {"state": "sending"})
    from server import publish_sync

    real = publish_sync.sync_woopsocial
    publish_sync.sync_woopsocial = lambda *a, **k: {}
    try:
        again = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    finally:
        publish_sync.sync_woopsocial = real
    assert again["count"] == 0


def test_rechecks_with_woopsocial_right_before_deleting(env, monkeypatch):
    from server import publish_sync

    # No sync first, so only the re-check at delete time can catch it.
    monkeypatch.setattr(publish_sync, "sync_woopsocial", lambda *a, **k: {})
    a = env.clip(0)
    env.publish([a], per_day=5)
    env.woop.set_status(_post(env, a), "PUBLISHED")
    env.db.record_clip_publish(a, "youtube", {"state": "published"})
    # The ledger thinks it is published; WoopSocial now says failed.
    env.woop.set_status(_post(env, a), "FAILED", error="later failure")
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert out["count"] == 0
    assert len(env.woop.media) == 1


def test_media_already_gone_counts_as_freed_and_a_500_stops(env):
    a, b, c = (env.clip(i) for i in range(3))
    env.publish([a, b, c], per_day=5)
    _published(env, [a, b, c])
    for cid in (a, b, c):
        env.db.record_clip_publish(cid, "youtube", {"state": "published"})
    gone = env.ledger()[0]["media_id"]
    del env.woop.media[gone]
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert out["count"] == 3
    # A 500 on delete stops the pass.
    e2 = [env.clip(i) for i in range(4, 6)]
    env.publish(e2, per_day=5)
    _published(env, e2)
    for cid in e2:
        env.db.record_clip_publish(cid, "youtube", {"state": "published"})

    real = ws.WoopSocialClient.delete_media

    def broken(self, media_id):
        raise ws.WoopSocialError("WoopSocial had a server error.")

    ws.WoopSocialClient.delete_media = broken
    try:
        out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    finally:
        ws.WoopSocialClient.delete_media = real
    assert out["count"] == 0


def test_still_full_after_freeing(env):
    a = env.clip(0, size=500)
    env.publish([a], per_day=5)
    _published(env, [a])
    env.db.record_clip_publish(a, "youtube", {"state": "published"})
    env.woop.fill(env.woop.used())   # even after freeing a, a 3000-byte clip doesn't fit
    big = env.clip(5, size=6000)
    out = env.publish([big], per_day=5)
    # A person's clip isn't dropped: it waits in the schedule.
    assert out["skipped"] == []
    reason = out["waiting"][0]["reason"]
    assert reason == woop.WAITING_FOR_ROOM
    assert env.row(big)["state"] == "waiting_space" and env.row(big)["retry_at"]
    assert "upgrade" not in reason.lower() and "plan" not in reason.lower()

    # A background run waits for room instead.
    bg = env.clip(6, size=6000)
    env.publish([bg], per_day=5, once=True)
    row = env.row(bg)
    assert row["state"] == "waiting_space"
    assert row["error_kind"] == "space" and row["retry_at"]
    assert row["error"] == woop.WAITING_FOR_ROOM

    # A post going out nudges it; once there is room it goes.
    env.woop.capacity = None
    other = env.clip(8)
    env.publish([other], per_day=5)
    env.woop.set_status(_post(env, other), "PUBLISHED")
    from server import publish_sync

    publish_sync.sync(env.db, env.data_dir)
    assert publish_retry.due(env.db)
    publish_retry.run_due(env.db, env.data_dir)
    assert env.row(bg)["state"] == "queued"


def test_waiting_for_room_is_tried_at_most_six_times_a_day(env):
    bg = env.clip(0)
    env.woop.fill(0)
    env.publish([bg], per_day=5, once=True)
    for _ in range(10):
        publish_retry.nudge_waiting(env.db)
        publish_retry.run_due(env.db, env.data_dir)
    assert publish_retry.space_tries_today(env.db, bg, "youtube") == 6
    assert env.row(bg)["state"] == "waiting_space"


def test_the_button_dry_run_then_free(env):
    ids = [env.clip(i) for i in range(3)]
    env.publish(ids, per_day=5)
    _published(env, ids)
    for cid in ids:
        env.db.record_clip_publish(cid, "youtube", {"state": "published"})
    keep = _snapshot(env, ids)
    seen = []
    from server.events import broadcaster

    real = broadcaster.publish
    broadcaster.publish = lambda e: seen.append(e)
    try:
        dry = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button",
                                          dry_run=True)
        assert dry["count"] == 3 and len(env.woop.media) == 3
        assert not env.woop.requests("DELETE")
        done = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    finally:
        broadcaster.publish = real
    assert done["count"] == 3 and env.woop.media == {}
    summary = woopsocial_space.summary(env.db)
    assert len(summary["recently_freed"]) == 3
    assert summary["copies"] == 0
    event = next(e for e in seen if e["type"] == "publish_space")
    assert event["reason"] == "button" and len(event["freed"]) == 3
    assert event["message"].endswith("Your clips are still in Clips Kitty.")
    assert _snapshot(env, ids) == keep


def test_a_freed_clip_is_posted_again_with_a_new_upload(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    first_media = env.ledger()[0]["media_id"]
    _published(env, [cid])
    env.db.record_clip_publish(cid, "youtube", {"state": "published"})
    woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert first_media not in env.woop.media
    env.woop.log.clear()

    env.publish([cid], per_day=5)   # the person's own Publish

    uploads = env.woop.requests("POST", "/media")
    assert len(uploads) == 1
    post = env.woop.posts[_post(env, cid)]
    used = post["content"][0]["media"][0]["mediaId"]
    assert used != first_media and used in env.woop.media


def test_backfill_learns_manual_publishes_once(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    env.db.conn.execute("DELETE FROM woopsocial_media")
    env.db.conn.commit()
    client = woop.make_client(env.data_dir)
    assert woopsocial_space.backfill(env.db, client, "proj1") == 1
    assert env.ledger()[0]["post_id"] == _post(env, cid)
    env.db.conn.execute("DELETE FROM woopsocial_media")
    env.db.conn.commit()
    assert woopsocial_space.backfill(env.db, client, "proj1") == 0


def test_a_post_made_on_woopsocial_with_the_same_upload_keeps_it(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    _published(env, [cid])
    env.db.record_clip_publish(cid, "youtube", {"state": "published"})
    media = env.ledger()[0]["media_id"]
    env.woop.make_post_by_hand(media, "acct1", status="NOT_STARTED")
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert out["count"] == 0 and media in env.woop.media
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=10, reason="auto")
    assert out["count"] == 0 and media in env.woop.media


def test_a_clip_deleted_in_the_app_keeps_its_woopsocial_copy(env):
    a, b = env.clip(0), env.clip(1)
    env.publish([a, b], per_day=5)
    _published(env, [a, b])
    for cid in (a, b):
        env.db.record_clip_publish(cid, "youtube", {"state": "published"})
    env.db.conn.execute("DELETE FROM clips WHERE id = ?", (a,))
    env.db.conn.commit()
    Path(env.db.get_clip(b)["path"]).unlink()   # b's file is missing
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert out["count"] == 0
    assert len(env.woop.media) == 2


def test_a_cut_off_send_whose_copy_was_freed_is_adopted_not_sent_again(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5, once=True)
    _published(env, [cid])
    env.db.record_clip_publish(cid, "youtube", {"state": "published"})
    media = env.ledger()[0]["media_id"]
    woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    # As if the app had stopped mid-send: the row still says "sending".
    env.db.record_clip_publish(cid, "youtube", {"state": "sending", "request_id": "", "media_id": media})
    env.db.conn.execute("UPDATE clip_publishes SET updated_at = '2000-01-01T00:00:00'")
    env.db.conn.commit()
    posts_before = len(env.woop.posts)
    out = woop.reconcile_sending(env.db, env.data_dir)
    assert out == {"adopted": 1, "failed": 0}
    assert env.row(cid)["state"] == "published"
    env.publish([cid], per_day=5, once=True)
    assert len(env.woop.posts) == posts_before


def test_freeing_code_never_deletes_anything_of_a_clip():
    banned = {"safe_delete", "discard", "remove", "unlink", "delete_clip", "rmtree", "rmdir"}
    for name in ("server/woopsocial_space.py", "server/publish_sync.py", "server/publish_retry.py"):
        tree = ast.parse((ROOT / name).read_text(encoding="utf-8"))
        called = {n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
                  for n in ast.walk(tree) if isinstance(n, ast.Call)}
        assert not (called & banned), (name, called & banned)
        imported = {a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
                    for a in n.names}
        assert not (imported & banned), name


def test_no_woopsocial_caveats_in_the_new_words():
    words = ["upgrade", "plan limit", "only 1 gb", "1 gb", "free plan", "paid plan", "not enough on"]
    texts = [
        (ROOT / "server/woopsocial_space.py").read_text(encoding="utf-8"),
        woop.WAITING_FOR_ROOM,
        (ROOT / "ui/src/renderer/src/components/ScheduleView.tsx").read_text(encoding="utf-8"),
        (ROOT / "ui/src/renderer/src/components/WoopSocialSpace.tsx").read_text(encoding="utf-8"),
    ]
    for text in texts:
        lowered = text.lower()
        for word in words:
            assert word not in lowered, word


def test_one_upload_of_the_same_size_frees_one_copy_not_two(env):
    old = [env.clip(i, size=4000) for i in range(3)]
    env.publish(old, per_day=5)
    _published(env, old)
    env.woop.fill(env.woop.used())    # exactly full
    new = env.clip(7, size=4000)
    out = env.publish([new], per_day=5)
    assert [s["clip_id"] for s in out["started"]] == [new]
    assert [r["clip_id"] for r in env.ledger() if r["freed_at"]] == [old[0]]


def test_the_freed_line_is_kept_in_the_activity_panel(env, monkeypatch):
    said: list[str] = []
    monkeypatch.setattr(woopsocial_space, "_activity_sink", said.append)
    old = [env.clip(i, size=4000) for i in range(2)]
    env.publish(old, per_day=5)
    _published(env, old)
    woopsocial_space.free_space(env.db, env.data_dir, need_bytes=1, reason="auto")
    assert len(said) == 1
    assert "Your clips are still in Clips Kitty." in said[0]
    assert '"Clip hook 0"' in said[0]


def test_the_watcher_registers_the_activity_panel(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi import FastAPI

    from core.state import StateDB
    from server import automation

    monkeypatch.setattr(woopsocial_space, "_activity_sink", None)

    class Quiet:
        def publish(self, _e):
            pass

    automation.install(FastAPI(), db=lambda: StateDB(tmp_path / "s.db"), worker=None,
                       broadcaster=Quiet(), options_from=lambda o: o,
                       publisher=lambda *a, **k: {})
    assert woopsocial_space._activity_sink is not None


def test_a_failed_post_the_app_posted_again_and_published_is_freed(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    first_post = _post(env, cid)
    first_media = env.ledger()[0]["media_id"]
    env.woop.set_status(first_post, "FAILED", error="WoopSocial had a server error.")
    from datetime import datetime, timedelta, timezone

    from server import publish_sync

    publish_sync.sync(env.db, env.data_dir)
    # Before the retry has published, the failed post's copy stays.
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert out["count"] == 0 and first_media in env.woop.media
    publish_retry.run_due(env.db, env.data_dir, now=datetime.now(timezone.utc) + timedelta(hours=1))
    second_post = _post(env, cid)
    assert second_post != first_post
    # Sent again but not out yet: still kept.
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert first_media in env.woop.media
    env.woop.set_status(second_post, "PUBLISHED")
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert first_media not in env.woop.media
    assert first_media in [f["media_id"] for f in out["freed"]]
    # The clip is untouched and still in the app.
    assert env.db.get_clip(cid) is not None and Path(env.db.get_clip(cid)["path"]).exists()


def test_a_failed_post_made_by_hand_with_the_apps_upload_is_never_freed(env):
    cid = env.clip(0)
    env.publish([cid], per_day=5)
    media = env.ledger()[0]["media_id"]
    env.woop.set_status(_post(env, cid), "PUBLISHED")
    theirs = env.woop.make_post_by_hand(media, "acct1", status="FAILED")
    assert theirs
    out = woopsocial_space.free_space(env.db, env.data_dir, need_bytes=None, reason="button")
    assert out["count"] == 0 and media in env.woop.media
