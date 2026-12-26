"""Clipto Mining: what the library keeps.

An old library gets empty columns and one empty table, with every channel off.
A video changes hands in one UPDATE, so a person's Skip always wins, and the
two halves of the sign-in are written by two threads without losing one.
"""

import sqlite3
import threading

import pytest

from campaigns.queue import campaign_posts, watch_posts
from core.state import CLIPTO_COLUMNS, StateDB

PAGE = "https://campaigns.example/c/campaigns/"


def _row(db, table):
    return dict(db.conn.execute(f"SELECT * FROM {table}").fetchone())


def _fill(db):
    watch = db.insert_watch("youtube", "UC1", name="Example", publish='{"mode": "auto"}')
    db.insert_watch_item("vid", watch_id=watch, state="waiting", title="Stream")
    campaign = db.insert_campaign("Mine", required_hashtags=["example"])
    db.insert_submission(campaign, "vid", 0, 30, "tiktok")
    return watch


def _item(db, **fields):
    watch = db.insert_watch("youtube", "UC1")
    db.insert_watch_item("vid", watch_id=watch, **{"state": "waiting", **fields})
    return db.watch_items()[0]["id"]


def test_a_new_library_has_every_channel_off(db):
    _fill(db)
    watch, item = _row(db, "watches"), _row(db, "watch_items")
    assert (watch["clipto"], watch["clipto_without"], watch["clipto_links"], watch["clipto_stopping"]) \
        == ("", "nothing", "[]", 0)
    assert (item["clipto_state"], item["clipto_campaign_id"], item["clipto_note"], item["clipto_next_at"]) \
        == ("", 0, "", 0)
    assert db.clipto_pages() == [] and db.clipto_lists() == {} and db.clipto_browser() == ""
    assert db.clipto_signin() == {"site": "", "api": ""}


def test_an_old_library_upgrades_and_keeps_what_it_had(tmp_path):
    if sqlite3.sqlite_version_info < (3, 35):
        pytest.skip("needs DROP COLUMN to build a library from before")
    path = tmp_path / "state.db"
    db = StateDB(path)
    _fill(db)
    db.conn.execute("DROP TABLE clipto_pages")
    db.conn.execute("DROP INDEX idx_campaigns_site")
    for table, columns in CLIPTO_COLUMNS.items():
        for column, _ in columns:
            db.conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    db.conn.commit()
    before = {table: _row(db, table) for table in CLIPTO_COLUMNS}
    db.close()

    for _ in range(2):      # the second start finds nothing left to do
        db = StateDB(path)
        for table, columns in CLIPTO_COLUMNS.items():
            now = _row(db, table)
            added = {column: now.pop(column) for column, _ in columns}
            assert now == before[table]
            assert set(added.values()) <= {"", 0, "nothing", "[]", "{}"}
        assert db.clipto_pages() == []
        db.close()


def test_a_persons_skip_wins(db):
    item = _item(db)
    assert db.move_clipto(item, "", "looking", "waiting", clipto_next_at=5)
    assert not db.move_clipto(item, "", "looking", "waiting")           # it moved already
    db.set_watch_item(item, state="skipped", reason="Skipped by you.")
    assert not db.move_clipto(item, "looking", "campaign", "waiting", clipto_campaign_id=3)
    row = db.get_watch_item(item)
    assert (row["clipto_state"], row["clipto_campaign_id"], row["reason"]) == ("looking", 0, "Skipped by you.")


def test_a_move_can_look_at_more_and_write_more(db):
    item = _item(db, state="queued", publish_state="publishing", clipto_state="campaign")
    ends = {"publish_state": "off", "clipto_note": "The campaign ended"}
    assert not db.move_clipto(item, "campaign", "ended", "queued", match={"publish_state": ""}, **ends)
    assert db.move_clipto(item, ("campaign", "looking"), "ended", ("queued", "waiting"),
                          match={"publish_state": ("", "publishing"), "publish_retry_at": 0}, **ends)
    row = db.get_watch_item(item)
    assert (row["clipto_state"], row["publish_state"], row["clipto_note"]) == ("ended", "off", "The campaign ended")
    with pytest.raises(ValueError):
        db.move_clipto(item, "ended", "normal", "queued", video_id="other")


def test_one_campaign_per_site_and_id(db):
    first = db.keep_site_campaign("content_rewards", "u-1", "Example Clipping", facts={"why": "name"})
    db.set_campaign(first, join_state="joined")
    assert db.keep_site_campaign("content_rewards", "u-1", "Another name", join_state="") == first
    kept = db.site_campaign("content_rewards", "u-1")
    assert (kept["name"], kept["join_state"], kept["facts"]) == ("Example Clipping", "joined", '{"why": "name"}')
    assert db.keep_site_campaign("content_rewards", "u-2", "Example Clipping") != first
    # The person's own campaigns have no site, and any number of them.
    assert db.insert_campaign("Mine") != db.insert_campaign("Mine")
    assert db.site_campaign("", "") is None
    with pytest.raises(sqlite3.IntegrityError):
        db.insert_campaign("Twice", site="content_rewards", site_id="u-1")


def test_the_index_reads_what_is_new_or_changed(db):
    site = "content_rewards"

    def to_read(before=0.0):
        return [r["address"][-1] for r in db.clipto_pages_to_read(site, undated_before=before)]

    db.list_clipto_pages([(site, PAGE + "a", "2026-12-01"), (site, PAGE + "b", "2026-12-02"),
                          (site, PAGE + "c", ""), ("reach", "https://reach.example/d", "")])
    assert to_read() == ["b", "a", "c"]
    for name in "abc":
        db.save_clipto_page(site, PAGE + name, name=f"Name {name}", links=["example"], read_at=100)
    assert to_read() == []
    db.list_clipto_pages([(site, PAGE + "a", "2026-12-01"), (site, PAGE + "b", "2026-12-09"), (site, PAGE + "c", "")])
    assert to_read() == ["b"]
    assert to_read(before=101) == ["b", "c"]            # no lastmod: again after a while
    b = next(r for r in db.clipto_pages(site) if r["address"].endswith("b"))
    assert (b["name"], b["links"]) == ("Name b", '["example"]')      # still found by its old name
    assert len(db.clipto_pages()) == 4


def test_the_app_keys(db):
    db.set_clipto_browser("msedge")
    db.set_clipto_list("sitemap", 10)
    db.set_clipto_list("reach", 20)
    assert db.clipto_browser() == "msedge"
    assert db.clipto_lists() == {"sitemap": 10, "reach": 20}
    with pytest.raises(ValueError):
        db.set_clipto_browser("firefox")
    with pytest.raises(ValueError):
        db.set_clipto_signin("token", "ok")
    db.set_flag("clipto_signin", "not json")
    assert db.clipto_signin() == {"site": "", "api": ""}
    assert db.set_clipto_signin("site", "ok") is True
    assert db.set_clipto_signin("site", "ok") is False      # said once
    assert db.clipto_signin() == {"site": "ok", "api": ""}


def test_two_threads_never_lose_each_others_half(tmp_path):
    path = tmp_path / "state.db"
    StateDB(path).close()
    failed = []

    def write(half):
        db = StateDB(path)
        try:
            for turn in range(40):
                db.set_clipto_signin(half, "ended" if turn % 2 else "ok")
                if db.clipto_signin()[half] != ("ended" if turn % 2 else "ok"):
                    failed.append(turn)
        except Exception as error:
            failed.append(error)
        finally:
            db.close()

    threads = [threading.Thread(target=write, args=(half,)) for half in ("site", "api")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    db = StateDB(path)
    assert failed == [] and db.clipto_signin() == {"site": "ended", "api": "ended"}
    db.close()


# ---- a library that grows for years ------------------------------------------------------------


def _video(db, watch, video, campaign, publish_state, post, **more):
    """A campaign's video with one post for it. Its number."""
    db.insert_watch_item(video, watch_id=watch, state="queued")
    db.conn.execute("UPDATE watch_items SET clipto_state = 'campaign', clipto_campaign_id = ?, publish_state = ? WHERE video_id = ?",
                    (campaign, publish_state, video))
    clip = db.conn.execute("SELECT COALESCE(MAX(clip_id), 0) + 1 FROM clip_publishes").fetchone()[0]
    db.record_clip_publish(clip, "tiktok", {"video_id": video, "start_s": 0, "end_s": 30, "state": post,
                                            "campaign_id": campaign, **more})
    return db.conn.execute("SELECT id FROM watch_items WHERE video_id = ?", (video,)).fetchone()[0]


def test_only_videos_something_can_become_of_are_settled(db):
    watch, one, other = db.insert_watch("youtube", "UC1"), db.insert_campaign("Mine"), db.insert_campaign("Other")
    _video(db, watch, "out", one, "done", "published")
    _video(db, watch, "failed", one, "done", "failed")
    _video(db, watch, "of another", one, "done", "queued", campaign_id=other)
    left = [_video(db, watch, "making", one, "", "published"),
            _video(db, watch, "off", one, "off", "published"),
            _video(db, watch, "tried again", one, "done", "failed", retry_at="2026-01-01T00:00:00+00:00"),
            *(_video(db, watch, state, one, "done", state) for state in ("queued", "processing", "sending", "waiting_space"))]
    assert [item["id"] for item in db.clipto_items_to_settle()] == left


def test_only_links_whose_review_is_due_are_read(db):
    campaign, now, day = db.insert_campaign("Mine"), 1_800_000_000.0, 86400

    def link(start, status="confirmed", due=now, sent=now - day, by="app"):
        db.insert_submission(campaign, "vid", start, start + 30, "tiktok", method="browser")
        db.conn.execute("UPDATE campaign_submissions SET status = ?, next_attempt_at = ?, sending_started_at = ?, sent_by = ? "
                        "WHERE start_s = ?", (status, due, sent, by, start))

    link(0, due=now + 1)
    link(1, sent=now - 30 * day)
    link(2, by="user")
    link(3, status="failed")
    link(4)
    link(5, status="rejected", due=now - 5)
    link(6, status="awaiting_confirmation", due=now - 9, sent=now - 30 * day + 1)
    assert [row["start_s"] for row in db.site_submissions_to_review(now, 30)] == [6, 5, 4]


def test_no_question_reads_every_post_there_is(tmp_path):
    """Asked for each video there ever was, every few seconds: with a whole
    reading of the posts each time, that grew with the square of the library."""
    db = StateDB(tmp_path / "state.db")
    db.conn.execute("DROP INDEX idx_clip_publishes_video")      # a library from before
    db.close()
    db, asked = StateDB(tmp_path / "state.db"), []
    item = {"video_id": "vid", "clipto_campaign_id": 1}
    db.conn.set_trace_callback(asked.append)
    db.clipto_items_to_attach()
    db.clipto_items_to_settle()
    db.clipto_campaigns_to_read()
    campaign_posts(db, item, ("published",))
    watch_posts(db, item, ("published",))
    db.conn.set_trace_callback(None)
    plans = [" / ".join(row["detail"] for row in db.conn.execute(f"EXPLAIN QUERY PLAN {sql}")) for sql in asked]
    db.close()
    assert len(plans) == 5 and all("idx_clip_publishes_video" in plan for plan in plans), plans
