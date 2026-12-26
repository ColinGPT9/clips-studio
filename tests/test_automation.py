"""Watched channels: a creator posts and Clips Kitty clips it, once.

The promises pinned here: adding a channel never queues its back catalogue, a
video becomes at most one job however it is seen (twice in one feed, by two
watches, after a restart, after a title change, or after being clipped by
hand), nothing live is handed to the downloader, content missed while the app
was closed is never silently lost, and nothing is published unless asked.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from campaign_fake import FakePublisher, link, webhook_destination
from discord_fake import CHANNEL_ID, FakeDiscordHTTP
from fastapi import FastAPI
from fastapi.testclient import TestClient

from campaigns import queue as campaign_queue
from core import queue
from core.state import StateDB
from server import automation
from sources.channel_feed import Channel, NewSourceVideo, Readiness

UC = "UC0123456789abcdefABCDEF"
START = 1_800_000_000.0
INTERVAL = 15 * 60


def yt(vid, title=None, published_at=0.0, channel=UC):
    return NewSourceVideo("youtube", channel, vid, f"https://www.youtube.com/watch?v={vid}",
                          title or f"Video {vid}", published_at)


class FakeFeed:
    def __init__(self):
        self.listings: dict[str, list] = {}
        self.ready: dict[str, Readiness] = {}
        self.fail: Exception | None = None
        self.readiness_calls: list[str] = []

    def resolve(self, platform, text):
        return Channel(platform, text, f"Channel {text}")

    def latest(self, platform, channel_key):
        if self.fail:
            raise self.fail
        return list(self.listings.get(channel_key, []))

    def clips(self, channel_key, **kwargs):
        return self.latest("twitch_clips", channel_key)

    def readiness(self, url, min_seconds=0):
        self.readiness_calls.append(url)
        found = self.ready.get(url, Readiness("ready", duration=3600))
        if found.state == "ready" and min_seconds and found.duration < min_seconds:
            return Readiness("skip", "Shorter than the minimum.", duration=found.duration)
        return found


class FakeWorker:
    def __init__(self):
        self.notified = 0

    def notify(self):
        self.notified += 1

    def progress_snapshot(self, job_id):
        return {"fraction": 0.5}


class FakeBroadcaster:
    def __init__(self):
        self.events = []

    def publish(self, event):
        self.events.append(event)


class Env:
    def __init__(self, tmp_path, feed=None, options_from=dict, texts=None):
        self.now = START
        self.feed = feed or FakeFeed()
        self.db_path = tmp_path / "state.db"
        self.worker = FakeWorker()
        self.published: list[dict] = []
        self.publish_calls = 0
        self.publish_error: Exception | None = None
        self.data_dir = tmp_path
        app = FastAPI()
        self.watcher = automation.install(
            app, db=self.db, worker=self.worker, broadcaster=FakeBroadcaster(),
            options_from=options_from, feed=self.feed, clock=lambda: self.now,
            interval_minutes=15, publisher=self.publisher, data_dir=tmp_path, texts=texts,
        )
        self.client = TestClient(app, base_url="http://127.0.0.1")

    def publisher(self, d, **kwargs):
        self.publish_calls += 1
        if self.publish_error:
            raise self.publish_error
        self.published.append(kwargs)
        # Like publish_clips: a time for each clip when spaced, none when sent now.
        when = "2026-09-24T13:00:00+00:00" if kwargs.get("per_day") else ""
        return {"started": [{"clip_id": c, "scheduled_for": when} for c in kwargs["clip_ids"]],
                "skipped": []}

    def db(self):
        return StateDB(self.db_path)

    def run(self, fn):
        d = self.db()
        try:
            return fn(d)
        finally:
            d.close()

    def enable(self):
        assert self.client.patch("/automation", json={"enabled": True}).status_code == 200

    def add(self, key=UC, platform="youtube"):
        response = self.client.post("/automation/watches", json={"platform": platform, "channel": key})
        assert response.status_code == 200, response.text
        return response.json()

    def later(self, seconds=INTERVAL + 1):
        self.now += seconds
        self.watcher.tick()

    def jobs(self):
        return self.run(lambda d: [dict(r) for r in d.list_jobs(limit=100)])

    def items(self, **params):
        return self.client.get("/automation/items", params=params).json()

    def item(self, video_id):
        return next(i for i in self.items() if i["video_id"] == video_id)

    def finish(self, video_id, status="done"):
        def go(d):
            job = d.job_for_video(video_id, ("queued", "running"))
            d.finish_job(job["id"], status)
            d.upsert_video(video_id, title="t")
            d.set_video_status(video_id, "done" if status == "done" else "failed")
        self.run(go)


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    e.enable()
    return e


def viewer_clip(views, slug="Moment"):
    return NewSourceVideo("twitch_clips", "streamer", f"tw_clip_{slug}",
                          f"https://clips.twitch.tv/{slug}", "Viewer title", START - 100,
                          views=views, clipper="HelpfulViewer", duration=42)


def add_clip_watch(env, **changes):
    response = env.client.post("/automation/watches", json={
        "platform": "twitch_clips", "channel": "streamer", "min_views": 10000, **changes})
    assert response.status_code == 200, response.text
    return response.json()


def test_a_channel_added_switched_off_is_left_alone_until_it_is_switched_on(env):
    """"Add a campaign" adds its creator's channel this way: after Cancel in the
    next box nothing of it may be clipped or posted."""
    clip = NewSourceVideo("youtube", UC, "yt_new", "https://youtu.be/new", "New", START - 100)
    env.feed.listings[UC] = [clip]
    added = env.client.post("/automation/watches", json={"platform": "youtube", "channel": UC, "enabled": False}).json()
    assert added["created"] and not added["enabled"]
    env.later()
    env.later()
    assert env.items() == [] and env.jobs() == []
    # One that is watched already stays as it is.
    env.client.patch(f"/automation/watches/{added['id']}", json={"enabled": True})
    again = env.client.post("/automation/watches", json={"platform": "youtube", "channel": UC, "enabled": False}).json()
    assert not again["created"] and again["enabled"]
    env.later()
    assert [i["status"] for i in env.items()] == ["earlier"] and env.jobs() == []


def test_a_viewer_clip_without_clips_left_keeps_no_place(env):
    """On "ask first", clips a person deleted instead of answering."""
    env.feed.listings["streamer"] = [viewer_clip(15000, f"Moment{i}") for i in range(4)]
    add_clip_watch(env, backfill=True, max_pending=2, publish={"mode": "ask", "platforms": ["youtube"]})
    env.watcher.tick()
    first, second = [i["video_id"] for i in env.items()]
    for video_id in (first, second):
        env.finish(video_id)
        env.run(lambda d, v=video_id: d.add_clip(v, 0, 42, 90, "hook"))
        env.later()
    env.later(5)
    assert len(env.jobs()) == 2  # both wait for an answer
    env.run(lambda d: [d.delete_clip(c["id"]) for c in d.clips_for_video(first)])
    env.later()
    env.later()
    assert len(env.jobs()) == 3


def test_clip_crossing_is_recorded_and_queued_once_across_restart(tmp_path):
    env = Env(tmp_path)
    env.enable()
    clip = viewer_clip(9999)
    env.feed.listings["streamer"] = [clip]
    watch = add_clip_watch(env)
    assert watch["min_minutes"] == 0 and watch["backlog"] == "all"
    env.watcher.tick()
    assert env.items() == [] and env.jobs() == []
    clip.views = 12431
    env.later()
    item = env.item(clip.video_id)
    assert item["views"] == 12431 and item["reached_at"] == env.now
    assert item["clipper"] == "HelpfulViewer" and len(env.jobs()) == 1
    payload = json.loads(env.jobs()[0]["payload"])
    assert payload["whole"] is True and payload["gaming"] is True
    env.later()
    restarted = Env(tmp_path, feed=env.feed)
    restarted.now = env.now + INTERVAL + 1
    restarted.watcher.tick()
    assert len(restarted.jobs()) == 1


@pytest.mark.parametrize("backfill", [False, True])
def test_clip_first_look_baseline_or_backfill(env, backfill):
    clip = viewer_clip(12431)
    env.feed.listings["streamer"] = [clip]
    add_clip_watch(env, backfill=backfill)
    env.watcher.tick()
    assert env.item(clip.video_id)["status"] == ("queued" if backfill else "earlier")
    assert env.item(clip.video_id)["reached_at"] == 0  # backfill is never claimed as a live crossing
    assert len(env.jobs()) == int(backfill)


def test_edited_clip_target_applies_on_next_poll(env):
    clip = viewer_clip(8000)
    env.feed.listings["streamer"] = [clip]
    watch = add_clip_watch(env)
    env.watcher.tick()
    assert env.items() == []
    response = env.client.patch(f"/automation/watches/{watch['id']}", json={"min_views": 7500})
    assert response.status_code == 200
    env.later()
    assert len(env.jobs()) == 1


def test_clip_watch_defaults_credit_the_actual_viewer(env):
    watch = add_clip_watch(env)
    assert watch["publish"]["footer"] == "Clipped by {clipper} on twitch.tv/{source_channel}"


def test_automatic_clip_watch_uses_consecutive_real_schedule_slots_once(env, monkeypatch):
    """Real watch orchestration and scheduler; only WoopSocial transport is offline."""
    from test_woopsocial_once import FakeWoop

    from server import woopsocial_service

    woop = FakeWoop()
    woop.install(monkeypatch)

    def publish(d, **kwargs):
        return woopsocial_service.publish_clips(d, env.data_dir, **kwargs)

    monkeypatch.setattr(env.watcher, "_publisher", publish)
    clips = [viewer_clip(12431, f"Automatic{i}") for i in range(5)]
    env.feed.listings["streamer"] = clips
    add_clip_watch(env, backfill=True, publish={
        "mode": "auto", "platforms": ["youtube"], "per_day": 5, "gap_hours": 1, "day_start": "09:00"})
    env.watcher.tick()
    assert len(env.jobs()) == 5
    for clip in clips:
        env.finish(clip.video_id)
        path = env.data_dir / f"{clip.video_id}.mp4"
        path.write_bytes(b"offline rendered clip fixture")
        env.run(lambda d, clip=clip, path=path: d.add_clip(
            clip.video_id, 0, 42, 100, clip.title, title=clip.title, path=str(path)))
    env.later(5)
    rows = env.run(lambda d: [dict(r) for r in d.conn.execute(
        "SELECT video_id, state, scheduled_for FROM clip_publishes ORDER BY scheduled_for")])
    assert len(rows) == 5 and len(woop.posts) == 5
    assert {row["state"] for row in rows} == {"queued"}
    times = [datetime.fromisoformat(row["scheduled_for"]) for row in rows]
    assert len(set(times)) == 5 and len({time.date() for time in times}) == 1
    assert all((later - earlier).total_seconds() == 3600 for earlier, later in zip(times, times[1:]))
    assert all("Clipped by HelpfulViewer" in post["text"] for post in woop.posts)
    env.later()
    restarted = Env(env.data_dir, feed=env.feed)
    monkeypatch.setattr(restarted.watcher, "_publisher", publish)
    restarted.now = env.now + INTERVAL + 1
    restarted.watcher.tick()
    assert len(woop.posts) == 5 and len(restarted.jobs()) == 5


def test_busy_clip_channel_caps_upcoming_items_and_rechecks_the_rest(env):
    clips = [viewer_clip(15000, f"Moment{i}") for i in range(20)]
    env.feed.listings["streamer"] = clips
    watch = add_clip_watch(env, backfill=True)
    assert watch["max_pending"] == 5 and watch["publish"]["per_day"] == 5
    env.watcher.tick()
    assert len(env.jobs()) == 5 and len(env.items()) == 5
    env.later()
    assert len(env.jobs()) == 5 and len(env.items()) == 5
    # A completed, fully delivered item frees one upcoming place.
    env.finish(clips[0].video_id)
    env.run(lambda d: d.set_watch_item(env.item(clips[0].video_id)["id"], publish_state="done"))
    env.later()
    assert len(env.jobs()) == 6 and len(env.items()) == 6


def test_deferred_backfills_stay_backfills_after_restart_while_real_crossing_is_distinct(env):
    clips = [viewer_clip(15000, f"Backfill{i}") for i in range(7)]
    crossing = viewer_clip(9999, "ActualCrossing")
    env.feed.listings["streamer"] = [*clips, crossing]
    add_clip_watch(env, backfill=True)
    env.watcher.tick()
    assert len(env.jobs()) == 5 and all(item["reached_at"] == 0 for item in env.items())
    for clip in clips[:5]:
        env.finish(clip.video_id)
        item_id = env.item(clip.video_id)["id"]
        env.run(lambda d, item_id=item_id: d.set_watch_item(item_id, publish_state="done"))
    crossing.views = 16000
    restarted = Env(env.data_dir, feed=env.feed)
    restarted.now = env.now + INTERVAL + 1
    restarted.watcher.tick()
    assert len(restarted.jobs()) == 8
    assert all(restarted.item(clip.video_id)["reached_at"] == 0 for clip in clips)
    assert restarted.item(crossing.video_id)["reached_at"] == restarted.now
    messages = [event["text"] for event in restarted.watcher.activity()["events"]]
    assert sum("already has" in message for message in messages) == 2
    assert sum("reached 16,000 views" in message for message in messages) == 1


def test_scheduled_clip_keeps_a_place_until_delivery(env):
    env.feed.listings["streamer"] = [viewer_clip(15000, f"Moment{i}") for i in range(5)]
    watch = add_clip_watch(env, backfill=True, max_pending=1)
    env.watcher.tick()
    first = env.items()[0]
    env.finish(first["video_id"])
    def scheduled(d):
        d.set_watch_item(first["id"], publish_state="done")
        clip_id = d.add_clip(first["video_id"], 0, 42, 100, "title")
        d.record_clip_publish(clip_id, "youtube", {"provider": "woopsocial", "video_id": first["video_id"], "state": "queued", "scheduled_for": "2099-01-01T00:00:00Z"})
    env.run(scheduled)
    env.later()
    assert len(env.jobs()) == 1 and watch["max_pending"] == 1


def test_overlapping_viewer_clips_share_one_vod_moment(env):
    first, overlap, later = [viewer_clip(15000, slug) for slug in ("First", "Overlap", "Later")]
    for clip, offset in ((first, 100), (overlap, 105), (later, 200)):
        clip.source_video_id = "12345"
        clip.vod_offset = offset
    env.feed.listings["streamer"] = [first, overlap, later]
    add_clip_watch(env, backfill=True)
    env.watcher.tick()
    assert len(env.jobs()) == 2
    assert env.item(overlap.video_id)["status"] == "skipped"
    assert "same Twitch VOD moment" in env.item(overlap.video_id)["reason"]
    env.later()
    assert len(env.jobs()) == 2


def test_clip_job_payload_removes_finder_modes_and_limits():
    watch = {"platform": "twitch_clips", "options": json.dumps({
        "longform": True, "long_clips": True, "sport": "football", "pipeline": "detector",
        "max_clips": 5, "min_score": 99, "focus": "wins", "vertical_live": True, "podcast": True})}
    payload = automation.job_payload(watch, "https://clips.twitch.tv/Moment")
    assert payload["whole"] and payload["gaming"]
    assert not any(key in payload for key in ("longform", "long_clips", "sport", "pipeline",
                                             "max_clips", "min_score", "focus", "vertical_live", "podcast"))


def watched(env, *videos, key=UC):
    """A watch whose first look saw `videos` (the back catalogue)."""
    env.feed.listings[key] = list(videos)
    watch = env.add(key)
    env.watcher.tick()
    return watch


def test_nothing_happens_until_automation_is_switched_on(tmp_path):
    e = Env(tmp_path)
    e.feed.listings[UC] = [yt("aaaaaaaaaaa")]
    e.add()
    e.watcher.tick()
    assert e.items() == []
    assert e.client.get("/automation").json()["enabled"] is False


def test_adding_a_channel_never_queues_its_back_catalogue(env):
    watched(env, yt("aaaaaaaaaaa"), yt("bbbbbbbbbbb"))
    assert env.jobs() == []
    assert {i["status"] for i in env.items()} == {"earlier"}


def test_a_new_upload_is_queued_once(env):
    watched(env, yt("aaaaaaaaaaa"))
    env.feed.listings[UC].insert(0, yt("newnewnew01"))
    env.later()
    jobs = env.jobs()
    assert len(jobs) == 1
    assert jobs[0]["video_id"] == "newnewnew01"
    assert json.loads(jobs[0]["payload"])["url"] == "https://www.youtube.com/watch?v=newnewnew01"
    assert env.item("newnewnew01")["status"] == "queued"
    # Nothing else was waiting, so the watch's go-ahead started the queue.
    assert env.run(queue.is_paused) is False
    assert env.worker.notified >= 1


def test_the_same_video_seen_again_or_retitled_is_not_a_second_job(env):
    watched(env)
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    env.feed.listings[UC] = [yt("newnewnew01", title="Retitled (and a new thumbnail)")]
    env.later()
    env.later()
    assert len(env.jobs()) == 1
    assert len(env.items()) == 1


def test_a_feed_that_repeats_an_entry_gives_one_job(env):
    watched(env)
    env.feed.listings[UC] = [yt("newnewnew01"), yt("newnewnew01")]
    env.later()
    assert len(env.jobs()) == 1


def test_two_watches_that_find_the_same_video_give_one_job(env):
    other = "UC" + "x" * 22
    watched(env)
    watched(env, key=other)
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.feed.listings[other] = [yt("newnewnew01", channel=other)]
    env.later()
    assert len(env.jobs()) == 1
    assert len(env.items()) == 1


def test_a_restart_does_not_queue_anything_twice(env, tmp_path):
    watched(env)
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    restarted = Env(tmp_path, feed=env.feed)
    restarted.now = env.now + INTERVAL + 1
    restarted.watcher.tick()
    restarted.later()
    assert len(restarted.jobs()) == 1


def test_a_video_already_clipped_by_hand_is_not_clipped_again(env):
    watched(env)
    env.run(lambda d: (d.upsert_video("newnewnew01"), d.set_video_status("newnewnew01", "done")))
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    assert env.jobs() == []
    item = env.item("newnewnew01")
    assert item["status"] == "skipped"
    assert "Already clipped" in item["reason"]


def test_a_video_already_in_the_queue_is_joined_not_duplicated(env):
    watched(env)
    job_id = env.run(lambda d: queue.enqueue(
        d, "process", {"url": "https://www.youtube.com/watch?v=newnewnew01"},
        video_id="newnewnew01"))
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    assert len(env.jobs()) == 1
    assert env.item("newnewnew01")["job_id"] == job_id


def test_a_full_queue_waits_and_then_queues(env):
    watched(env)
    for n in range(queue.MAX_ACTIVE):
        env.run(lambda d, n=n: queue.enqueue(d, "process", {"url": f"u{n}"}, video_id=f"other{n}"))
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    item = env.item("newnewnew01")
    assert item["status"] == "waiting_for_queue"
    assert "room in the queue" in item["reason"]
    env.run(lambda d: d.finish_job(d.job_for_video("other0", ("queued",))["id"], "done"))
    env.later(5)
    assert env.item("newnewnew01")["status"] == "queued"


def test_staged_videos_are_not_started_by_a_watch(env):
    watched(env)
    env.run(lambda d: queue.enqueue(d, "process", {"url": "staged"}, video_id="staged01"))
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    assert env.item("newnewnew01")["status"] == "queued"
    assert env.run(queue.is_paused) is True  # the user has not pressed Start


def test_a_new_video_does_not_undo_a_stop_that_is_under_way(env):
    """The page says "the current video finishes, then the queue stops"."""
    watched(env)
    env.run(lambda d: queue.enqueue(d, "process", {"url": "u"}, video_id="running01"))
    env.run(lambda d: (d.claim_next_job(), queue.set_paused(d, True)))
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    item = env.item("newnewnew01")
    assert (item["status"], item["queue_paused"]) == ("queued", True) and env.run(queue.is_paused)
    env.finish("running01", "done")
    env.later()
    assert env.run(queue.is_paused)
    # One the person asks for is a go of its own.
    env.run(lambda d: d.drop_waiting_job(item["job_id"]))
    env.run(lambda d: d.set_watch_item(item["id"], state="waiting", job_id=0, requested=1))
    env.watcher.tick()
    assert not env.run(queue.is_paused)


def test_a_live_video_waits_until_it_has_finished(env):
    watched(env)
    url = "https://www.youtube.com/watch?v=livelive001"
    env.feed.ready[url] = Readiness("not_yet", "Still live.")
    env.feed.listings[UC] = [yt("livelive001")]
    env.later()
    assert env.jobs() == []
    assert env.item("livelive001")["status"] == "waiting_for_video"
    env.later(60)  # not due yet: no second look within the recheck window
    assert env.feed.readiness_calls.count(url) == 1
    env.feed.ready[url] = Readiness("ready", duration=7200)
    env.later(automation.RECHECK_SECONDS)
    assert env.item("livelive001")["status"] == "queued"


def test_a_video_that_never_finishes_is_eventually_set_aside(env):
    watched(env)
    url = "https://www.youtube.com/watch?v=premiere001"
    env.feed.ready[url] = Readiness("not_yet", "Premieres next month.")
    env.feed.listings[UC] = [yt("premiere001")]
    env.later()
    env.later(automation.GIVE_UP_SECONDS + 1)
    assert env.item("premiere001")["status"] == "skipped"


def test_shorts_are_not_clipped(env):
    watched(env)
    env.feed.ready["https://www.youtube.com/watch?v=shortshort1"] = Readiness("ready", duration=41)
    env.feed.listings[UC] = [yt("shortshort1")]
    env.later()
    assert env.jobs() == []
    assert env.item("shortshort1")["status"] == "skipped"


def test_a_platform_that_cannot_be_read_says_so_and_loses_nothing(env):
    watched(env)
    env.feed.fail = OSError("503 Service Unavailable")
    env.later()
    watch = env.client.get("/automation/watches").json()[0]
    assert "503" in watch["last_error"]
    env.feed.fail = None
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    watch = env.client.get("/automation/watches").json()[0]
    assert watch["last_error"] == ""
    assert len(env.jobs()) == 1


# ---- catching up after being closed ------------------------------------------


def closed_for_a_while(env, backlog, *videos):
    watch = watched(env)
    env.client.patch(f"/automation/watches/{watch['id']}", json={"backlog": backlog})
    env.feed.listings[UC] = list(videos)
    env.later(10 * INTERVAL)


def test_catch_up_newest_only_by_default(env):
    closed_for_a_while(env, "newest", yt("cccccccccc3"), yt("bbbbbbbbbb2"), yt("aaaaaaaaaa1"))
    assert [j["video_id"] for j in env.jobs()] == ["cccccccccc3"]
    skipped = [i for i in env.items() if i["status"] == "skipped"]
    assert len(skipped) == 2  # listed, one click from being clipped
    assert all("wasn't watching" in i["reason"] for i in skipped)


def test_catch_up_all(env):
    closed_for_a_while(env, "all", yt("cccccccccc3"), yt("bbbbbbbbbb2"))
    assert len(env.jobs()) == 2


def test_catch_up_none_keeps_everything_for_you_to_choose(env):
    closed_for_a_while(env, "none", yt("cccccccccc3"), yt("bbbbbbbbbb2"))
    assert env.jobs() == []
    assert len([i for i in env.items() if i["status"] == "skipped"]) == 2


def test_catch_up_last_day(env):
    now = START + 10 * INTERVAL  # when the catch-up look happens
    closed_for_a_while(
        env, "day",
        yt("cccccccccc3", published_at=now - 3600),
        yt("bbbbbbbbbb2", published_at=now - 2 * 3600),
        yt("aaaaaaaaaa1", published_at=now - 3 * 86400),
    )
    assert sorted(j["video_id"] for j in env.jobs()) == ["bbbbbbbbbb2", "cccccccccc3"]


def test_two_uploads_between_normal_looks_are_both_clipped(env):
    watched(env)
    env.feed.listings[UC] = [yt("cccccccccc3"), yt("bbbbbbbbbb2")]
    env.later()
    assert len(env.jobs()) == 2


def test_clip_this_takes_a_set_aside_video(env):
    watched(env, yt("aaaaaaaaaaa"))
    item = env.item("aaaaaaaaaaa")
    response = env.client.post(f"/automation/items/{item['id']}/queue")
    assert response.status_code == 200
    env.later(5)
    assert env.item("aaaaaaaaaaa")["status"] == "queued"


# ---- after the clips exist ---------------------------------------------------


def with_publish_mode(env, mode):
    watch = watched(env)
    env.client.patch(f"/automation/watches/{watch['id']}",
                     json={"publish": {"mode": mode, "platforms": ["youtube"]}})
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    return watch


class FakeTexts:
    def __init__(self, away=True):
        self.is_away = away
        self.applied = self.ticks = 0

    def away(self, d):
        return self.is_away

    def apply(self, d, watcher, *, approve, decline):
        self.applied += 1

    def tick(self, d, watcher):
        self.ticks += 1


def test_away_gate_holds_auto_without_replacing_publishing(tmp_path):
    texts = FakeTexts()
    env = Env(tmp_path, texts=texts)
    env.enable()
    publishing_watch(env)
    finished_with_clips(env)
    env.later(5)
    assert env.item('newnewnew01')['publish_state'] == 'ask' and not env.published
    env.client.patch('/automation', json={'enabled': False})
    item_id = env.item('newnewnew01')['id']
    env.client.post(f'/automation/items/{item_id}/publish')
    env.watcher.tick()
    assert len(env.published) == 1 and texts.applied and texts.ticks
    env.watcher.tick()
    assert len(env.published) == 1


def test_away_off_preserves_automatic_publishing(tmp_path):
    env = Env(tmp_path, texts=FakeTexts(away=False))
    env.enable()
    publishing_watch(env)
    finished_with_clips(env)
    env.later(5)
    assert env.item('newnewnew01')['publish_state'] == 'done' and len(env.published) == 1


@pytest.mark.parametrize('source', ['button', 'typed'])
def test_remote_first_answer_wins_and_publishes_with_watching_off(tmp_path, monkeypatch, source):
    from server import text_updates

    runtime = text_updates.TextUpdates(lambda: StateDB(tmp_path / 'state.db'), tmp_path,
                                       clock=lambda: env.now, model_factory=lambda *_: None)
    env = Env(tmp_path, texts=runtime)
    env.enable()
    env.run(lambda d: runtime.configure(d, {'enabled': True}))
    env.run(lambda d: text_updates.store_settings(d, {'away_from_desk': True}))
    publishing_watch(env)
    finished_with_clips(env)
    env.later(5)
    item = env.item('newnewnew01')
    assert item['publish_state'] == 'ask' and len(env.run(runtime.pending)) == 1
    assert env.run(lambda d: text_updates.claim(d, item['id'], 'approve', 'discord', env.now, source=source))
    assert not env.run(lambda d: text_updates.claim(d, item['id'], 'deny', 'discord', env.now))
    env.client.post(f"/automation/items/{item['id']}/skip")
    assert env.item('newnewnew01')['publish_state'] == 'ask'
    env.client.patch('/automation', json={'enabled': False})
    env.watcher.tick()
    env.watcher.tick()
    assert len(env.published) == 1 and env.item('newnewnew01')['publish_state'] == 'done'


def test_remote_deny_frees_a_viewer_clip_place(tmp_path):
    from server import text_updates

    runtime = text_updates.TextUpdates(lambda: StateDB(tmp_path / 'state.db'), tmp_path,
                                       clock=lambda: env.now, model_factory=lambda *_: None)
    env = Env(tmp_path, texts=runtime)
    env.enable()
    env.run(lambda d: runtime.configure(d, {'enabled': True}))
    env.run(lambda d: text_updates.store_settings(d, {'away_from_desk': True}))
    env.feed.listings['streamer'] = [viewer_clip(12000, 'Pending')]
    add_clip_watch(env, backfill=True, max_pending=1, publish={'mode': 'auto', 'platforms': ['youtube']})
    env.watcher.tick()
    first = env.items()[0]
    env.finish(first['video_id'])
    env.run(lambda d: d.add_clip(first['video_id'], 0, 10, 90, 'Viewer clip'))
    env.later(5)
    assert env.run(lambda d: text_updates.claim(d, first['id'], 'deny', 'discord', env.now))
    env.watcher.tick()
    assert env.item(first['video_id'])['publish_state'] == 'off' and not env.published
    env.feed.listings['streamer'].append(viewer_clip(12000, 'Next'))
    env.later()
    assert len(env.jobs()) == 2


@pytest.mark.parametrize('event', ['run_failed', 'publish_failed'])
def test_failure_updates_send_once_after_retries_are_not_pending(tmp_path, event):
    import secrets

    from campaigns.discord_webhook import SendResult
    from server import text_updates

    class Bot:
        connected = True

        def __init__(self):
            self.messages = []

        def send(self, channel, payload):
            self.messages.append(payload)
            return SendResult('ok', message_id=str(secrets.randbits(62)))

        def edit(self, *args):
            return SendResult('ok')

    bot = Bot()
    runtime = text_updates.TextUpdates(lambda: StateDB(tmp_path / 'state.db'), tmp_path,
                                       bot=bot, clock=lambda: env.now, model_factory=lambda *_: None)
    env = Env(tmp_path, texts=runtime)
    env.enable()
    env.run(lambda d: runtime.configure(d, {'enabled': True, 'events': [event]}))
    env.run(lambda d: text_updates.store_settings(d, {'channel_id': str(secrets.randbits(62))}))
    publishing_watch(env, mode='ask')
    if event == 'run_failed':
        env.finish('newnewnew01', status='failed')
    else:
        finished_with_clips(env)
        env.run(lambda d: d.set_watch_item(env.item('newnewnew01')['id'], publish_state='ask', publish_error='Fixture failure'))
    env.later(5)
    env.watcher.tick()
    assert len(bot.messages) == 1 and 'failed' in bot.messages[0]['content'].lower()
    restarted = Env(tmp_path, feed=env.feed, texts=runtime)
    restarted.now = env.now
    restarted.watcher.tick()
    assert len(bot.messages) == 1


def test_enabling_updates_baselines_old_asks_and_restart_keeps_new_request(tmp_path):
    from server import text_updates

    runtime = text_updates.TextUpdates(lambda: StateDB(tmp_path / 'state.db'), tmp_path,
                                       clock=lambda: env.now, model_factory=lambda *_: None)
    env = Env(tmp_path, texts=runtime)
    env.enable()
    publishing_watch(env, mode='ask')
    finished_with_clips(env)
    env.later(5)
    env.run(lambda d: runtime.configure(d, {'enabled': True}))
    env.watcher.tick()
    assert env.run(runtime.pending) == []
    env.feed.listings[UC] = [yt('nextnewnew01')]
    env.later()
    finished_with_clips(env, 'nextnewnew01')
    env.later(5)
    before = env.run(runtime.pending)
    assert len(before) == 1
    restarted = Env(tmp_path, feed=env.feed, texts=runtime)
    restarted.now = env.now
    restarted.watcher.tick()
    assert env.run(runtime.pending)[0]['line'] == before[0]['line']
    assert env.run(lambda d: d.conn.execute("SELECT COUNT(*) FROM text_updates WHERE event='ask' AND state!='baseline'").fetchone()[0]) == 1
    env.run(lambda d: runtime.configure(d, {'enabled': False}))
    env.run(lambda d: runtime.configure(d, {'enabled': True}))
    env.watcher.tick()
    assert env.run(runtime.pending) == []


def test_clip_update_outbox_schedules_posts_and_failures_once(posted_env):
    import secrets

    from campaigns.discord_webhook import SendResult
    from server import text_updates

    env = posted_env

    class Bot:
        connected = True

        def __init__(self):
            self.posts, self.edits = [], []

        def send(self, channel, payload):
            self.posts.append(payload)
            return SendResult('ok', message_id=str(secrets.randbits(62)))

        def edit(self, channel, message, payload):
            self.edits.append(payload)
            return SendResult('ok')

    bot = Bot()
    runtime = text_updates.TextUpdates(env.db, env.data_dir, bot=bot, clock=lambda: env.now,
                                       model_factory=lambda *_: None)
    env.watcher._texts = runtime
    env.run(lambda d: runtime.configure(d, {'enabled': True, 'events': ['ready', 'scheduled', 'live', 'rejected']}))
    env.run(lambda d: text_updates.store_settings(d, {'channel_id': str(secrets.randbits(62)), 'away_from_desk': True}))
    publishing_watch(env)
    finished_with_clips(env)
    env.later(5)
    item = env.item('newnewnew01')
    assert len([post for post in bot.posts if post['components']]) == 1
    env.watcher.tick()
    assert len([post for post in bot.posts if post['components']]) == 1
    env.run(lambda d: runtime.configure(d, {'show_dmca': False}))
    env.watcher.tick()
    assert bot.edits and len(bot.edits[-1]['components'][0]['components']) == 2
    assert not any(button['disabled'] for button in bot.edits[-1]['components'][0]['components'])
    env.client.post(f"/automation/items/{item['id']}/publish")
    env.watcher.tick()
    env.run(lambda d: d._write("UPDATE clip_publishes SET scheduled_for='2026-11-01T14:00:00Z'", ()))
    env.watcher.tick()
    assert any('Scheduled' in post['content'] and '2026-11-01T14:00:00Z' in post['content'] for post in bot.posts)
    env.run(lambda d: d._write("UPDATE clip_publishes SET state='published'", ()))
    env.watcher.tick()
    assert any('Posted' in post['content'] for post in bot.posts)
    env.run(lambda d: d._write("UPDATE clip_publishes SET state='failed'", ()))
    env.run(lambda d: d.set_watch_item(item['id'], delivery_retries=3, publish_retry_at=0))
    env.watcher.tick()
    before = len(bot.posts)
    env.watcher.tick()
    assert len(bot.posts) == before and any('rejected' in post['content'] for post in bot.posts)
    assert 'Scheduled' not in env.run(lambda d: runtime.real_state(d, item['id']))
    assert bot.edits and all(button['disabled'] for button in bot.edits[-1]['components'][0]['components'])
    env.run(lambda d: runtime.configure(d, {'enabled': False}))
    env.watcher.tick()
    assert len(bot.posts) == before


@pytest.mark.parametrize("mode, expected", [("off", "off"), ("ask", "ask")])
def test_finished_clips_wait_to_be_asked_or_stay_put(env, mode, expected):
    with_publish_mode(env, mode)
    env.later(5)
    assert env.item("newnewnew01")["publish_state"] == ""  # not done yet
    env.finish("newnewnew01")
    env.later(5)
    item = env.item("newnewnew01")
    assert item["status"] == "complete"
    assert item["publish_state"] == expected


def test_a_failed_run_is_not_published(env):
    with_publish_mode(env, "ask")
    env.finish("newnewnew01", status="failed")
    env.later(5)
    item = env.item("newnewnew01")
    assert item["status"] == "failed"
    assert item["publish_state"] == ""


def test_watch_options_reach_the_job(env):
    watch = watched(env)
    env.client.patch(f"/automation/watches/{watch['id']}",
                     json={"preset": "podcast", "options": {"max_clips": 4}})
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    payload = json.loads(env.jobs()[0]["payload"])
    assert payload["podcast"] is True and payload["max_clips"] == 4
    assert "preset" not in payload


def test_a_watchs_options_never_make_its_jobs_replace_clips(env):
    """Only Make clips again's own route queues a job that replaces a video's
    clips (#190). A watch's saved options are free-form here (`env` saves
    them unchecked, as a hand-written or older row could hold anything):
    the flag among them is dropped, the rest reach the job."""
    watch = watched(env)
    env.client.patch(f"/automation/watches/{watch['id']}",
                     json={"options": {"replace_untouched": True, "max_clips": 4}})
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    payload = json.loads(env.jobs()[0]["payload"])
    assert payload["max_clips"] == 4 and "replace_untouched" not in payload


def test_legacy_cli_channels_come_across_switched_off(tmp_path):
    path = tmp_path / "old.db"
    d = StateDB(path)
    d.conn.execute("DELETE FROM app_state WHERE key = 'watches_imported'")
    d.add_channel(UC, "Some Channel")
    d.close()
    d = StateDB(path)
    rows = d.list_watches()
    d.close()
    assert [(r["channel_key"], r["enabled"]) for r in rows] == [(UC, 0)]


# ---- publishing --------------------------------------------------------------


def finished_with_clips(env, video_id="newnewnew01", n=3):
    env.finish(video_id)
    env.run(lambda d: [d.add_clip(video_id, i * 10.0, i * 10.0 + 8, 90 - i, f"hook {i}")
                       for i in range(n)])


def publishing_watch(env, mode="auto", **publish):
    watch = watched(env)
    settings = {"mode": mode, "platforms": ["youtube", "tiktok"], "per_day": 3,
                "footer": "Full video: {source_url}", **publish}
    env.client.patch(f"/automation/watches/{watch['id']}", json={"publish": settings})
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    return watch


@pytest.fixture
def posted_env(env, monkeypatch):
    """Record real provider rows, with no posts in the publish call's answer."""
    monkeypatch.setattr("server.posts.sent_stamp", lambda: datetime.fromtimestamp(env.now, timezone.utc).isoformat())

    def publish(d, **kwargs):
        env.published.append(kwargs)
        writer = FakePublisher(d)
        for clip_id in kwargs["clip_ids"]:
            # TikTok was requested too, but the provider didn't accept it.
            writer.publish(clip_id, ["youtube"])
        if env.publish_error:
            raise env.publish_error
        return {"started": [], "skipped": []}

    monkeypatch.setattr(env.watcher, "_publisher", publish)
    return env


def _advance_links(env, http):
    env.run(lambda d: campaign_queue.advance(d, env.data_dir, now=env.now, http=http))


def test_watch_sends_the_title_and_public_link_once_when_live(posted_env):
    env = posted_env
    destination = env.run(lambda d: webhook_destination(d, env.data_dir))
    publishing_watch(env, discord_destination_id=destination, max_posts=1)
    finished_with_clips(env)
    env.later(5)
    clip_id = env.published[0]["clip_ids"][0]
    rows = env.run(lambda d: [dict(r) for r in d.list_submissions()])
    assert [(r["clip_id"], r["platform"], r["status"]) for r in rows] == [
        (clip_id, "youtube", "waiting_publication")]
    http = FakeDiscordHTTP((200, {"id": "600000000000000001", "channel_id": CHANNEL_ID}))
    _advance_links(env, http)
    assert http.calls == []
    env.run(lambda d: FakePublisher(d).refresh(clip_id, "youtube", "published"))
    env.later(60)
    _advance_links(env, http)
    assert http.calls == [], "published without a link still waits"
    env.run(lambda d: FakePublisher(d).refresh(clip_id, "youtube", "published", url=link("youtube")))
    env.later(60)
    _advance_links(env, http)
    env.later(60)
    _advance_links(env, http)
    response = env.client.post(f"/automation/items/{env.item('newnewnew01')['id']}/publish")
    assert response.status_code == 200
    env.later(60)
    _advance_links(env, http)
    assert [call["json"]["content"] for call in http.calls] == [f"hook 0\n{link('youtube')}"]


def test_watches_share_one_discord_campaign_per_destination(posted_env):
    env = posted_env
    destination = env.run(lambda d: webhook_destination(d, env.data_dir))
    publishing_watch(env, discord_destination_id=destination, max_posts=1)
    finished_with_clips(env)
    env.later(5)
    other = "UC" + "x" * 22
    watch = watched(env, key=other)
    response = env.client.patch(f"/automation/watches/{watch['id']}", json={"publish": {
        "mode": "auto", "platforms": ["youtube"], "discord_destination_id": destination, "max_posts": 1}})
    assert response.status_code == 200
    env.feed.listings[other] = [yt("another0001", channel=other)]
    env.later()
    finished_with_clips(env, video_id="another0001")
    env.later(5)
    rows = env.run(lambda d: [dict(r) for r in d.list_submissions()])
    assert len(rows) == 2
    assert len({row["campaign_id"] for row in rows}) == 1
    assert env.run(lambda d: len(d.list_campaigns())) == 1


def test_watch_recovers_attachments_after_partial_publish_and_restart(posted_env, tmp_path, monkeypatch):
    env = posted_env
    destination = env.run(lambda d: webhook_destination(d, env.data_dir))
    publishing_watch(env, discord_destination_id=destination, max_posts=1)
    finished_with_clips(env)
    env.publish_error = RuntimeError("Interrupted after one platform accepted the post")

    def interrupted(*args):
        raise RuntimeError("Closed before attachment")

    monkeypatch.setattr(env.watcher, "_attach_discord_links", interrupted)
    with pytest.raises(RuntimeError, match="Closed before attachment"):
        env.later(5)
    assert env.item("newnewnew01")["publish_state"] == "ask"
    restarted = Env(tmp_path, feed=env.feed)
    restarted.now = env.now + 60
    response = restarted.client.patch("/automation", json={"enabled": False})
    assert response.status_code == 200
    restarted.watcher.tick()
    rows = restarted.run(lambda d: [dict(r) for r in d.list_submissions()])
    assert len(rows) == 1
    clip_id = rows[0]["clip_id"]
    restarted.run(lambda d: FakePublisher(d).refresh(clip_id, "youtube", "published", url=link("youtube")))
    http = FakeDiscordHTTP((200, {"id": "600000000000000001", "channel_id": CHANNEL_ID}))
    _advance_links(restarted, http)
    # A re-render replaces the id and window, while the post keeps its identity.
    def rerender(d):
        clip = d.get_clip(clip_id)
        new_id = d.add_clip(clip["video_id"], 1, clip["end_s"], 95, "New render")
        d.follow_clip_id(clip_id, new_id)
        d.follow_chosen_clip(clip["video_id"], (clip["start_s"], clip["end_s"]), (1, clip["end_s"]))
        d.delete_clip(clip_id)

    restarted.run(rerender)
    restarted.later(60)
    _advance_links(restarted, http)
    again = Env(tmp_path, feed=env.feed)
    again.now = restarted.now + 60
    again.watcher.tick()
    _advance_links(again, http)
    assert len(http.calls) == 1
    assert again.run(lambda d: len(d.list_submissions())) == 1
    assert again.run(lambda d: len(d.list_campaigns())) == 1


def test_watch_without_a_destination_keeps_publishing_without_discord(posted_env):
    env = posted_env
    env.run(lambda d: webhook_destination(d, env.data_dir))
    publishing_watch(env, max_posts=1)
    finished_with_clips(env)
    env.later(5)
    env.later(60)
    http = FakeDiscordHTTP()
    _advance_links(env, http)
    assert len(env.published) == 1
    assert env.item("newnewnew01")["publish_state"] == "done"
    assert env.run(lambda d: d.list_campaigns()) == []
    assert http.calls == []


def test_watch_validates_and_clears_its_discord_destination(env):
    watch = watched(env)
    destination = env.run(lambda d: webhook_destination(d, env.data_dir))
    path = f"/automation/watches/{watch['id']}"
    response = env.client.patch(path, json={"publish": {"discord_destination_id": destination + 1}})
    assert response.status_code == 400
    response = env.client.post("/automation/watches", json={
        "platform": "twitch", "channel": "example", "publish": {"discord_destination_id": destination + 1}})
    assert response.status_code == 400
    response = env.client.patch(path, json={"publish": {"discord_destination_id": destination}})
    assert response.status_code == 200
    assert response.json()["publish"]["discord_destination_id"] == destination
    response = env.client.patch(path, json={"publish": {"discord_destination_id": None}})
    assert response.status_code == 200
    assert response.json()["publish"]["discord_destination_id"] is None


def test_automatic_publishes_once_with_the_watchs_settings(env):
    publishing_watch(env)
    finished_with_clips(env)
    env.later(5)
    env.later(5)
    assert len(env.published) == 1
    sent = env.published[0]
    assert len(sent["clip_ids"]) == 3
    assert sent["platforms"] == ["youtube", "tiktok"]
    assert sent["per_day"] == 3
    assert sent["footer"] == "Full video: https://www.youtube.com/watch?v=newnewnew01"
    assert env.item("newnewnew01")["publish_state"] == "done"


def test_a_publish_the_app_stopped_in_the_middle_of_runs_again(env, tmp_path):
    publishing_watch(env, mode="ask")
    finished_with_clips(env)
    env.later(5)
    item = env.item("newnewnew01")
    env.run(lambda d: d.set_watch_item(item["id"], publish_state="publishing"))
    restarted = Env(tmp_path, feed=env.feed)
    restarted.now = env.now + 5
    restarted.watcher.tick()
    # Runs again; publish_clips(once=True) is what keeps that from double posting.
    assert len(restarted.published) == 1
    assert restarted.item("newnewnew01")["publish_state"] == "done"


def test_ask_first_publishes_when_told_to(env):
    publishing_watch(env, mode="ask")
    finished_with_clips(env)
    env.later(5)
    item = env.item("newnewnew01")
    assert item["publish_state"] == "ask" and env.published == []
    response = env.client.post(f"/automation/items/{item['id']}/publish")
    assert response.status_code == 200
    env.later(5)
    assert len(env.published) == 1
    assert env.item("newnewnew01")["publish_state"] == "done"


def test_publish_is_refused_before_the_clips_exist(env):
    publishing_watch(env, mode="ask")
    item = env.item("newnewnew01")
    assert env.client.post(f"/automation/items/{item['id']}/publish").status_code == 409


def test_an_approved_publish_goes_out_even_with_watching_switched_off(env):
    publishing_watch(env, mode="ask")
    finished_with_clips(env)
    env.later(5)
    env.client.patch("/automation", json={"enabled": False})
    env.client.post(f"/automation/items/{env.item('newnewnew01')['id']}/publish")
    env.later(5)
    assert len(env.published) == 1


def test_a_publish_that_cannot_start_falls_back_to_asking(env):
    publishing_watch(env)
    finished_with_clips(env)
    env.publish_error = RuntimeError("WoopSocial isn't set up. Add your key in Settings.")
    env.later(5)
    item = env.item("newnewnew01")
    assert item["publish_state"] == "ask"
    assert "isn't set up" in item["publish_error"]


def test_no_platforms_chosen_means_asking_not_guessing(env):
    publishing_watch(env, platforms=[])
    finished_with_clips(env)
    env.later(5)
    item = env.item("newnewnew01")
    assert env.published == []
    assert item["publish_state"] == "ask"


def test_a_run_with_no_clips_has_nothing_to_publish(env):
    publishing_watch(env)
    env.finish("newnewnew01")
    env.later(5)
    assert env.published == []
    assert env.item("newnewnew01")["publish_state"] == "done"


def test_the_footer_placeholders_are_filled_and_other_braces_kept():
    watch = {"name": "LTT", "channel_key": UC, "platform": "youtube"}
    item = {"url": "https://youtu.be/x", "title": "Title"}
    got = automation.render_footer(
        "{source_title} on {source_platform} by {source_channel}: {source_url} {not_a_field}",
        item, watch,
    )
    assert got == "Title on YouTube by LTT: https://youtu.be/x {not_a_field}"


# ---- hands-off: an always-on PC with nobody watching --------------------------


class Unreachable(Exception):
    """What a network blip, a 5xx or a 429 looks like to the watcher."""

    retryable = True


def test_a_channel_can_be_added_hands_off_in_one_step(env):
    env.feed.listings[UC] = []
    response = env.client.post("/automation/watches", json={
        "platform": "youtube", "channel": UC,
        "publish": {"mode": "auto", "platforms": ["youtube", "tiktok"]},
    })
    assert response.status_code == 200
    publish = response.json()["publish"]
    assert publish["mode"] == "auto" and publish["platforms"] == ["youtube", "tiktok"]
    assert publish["per_day"] == 5  # the rest keeps its defaults


def test_a_failed_run_is_tried_again_twice_then_left(env):
    publishing_watch(env)
    for delay in automation.PROCESS_RETRY_DELAYS:
        env.finish("newnewnew01", status="failed")
        env.later(5)  # schedules the retry
        assert env.item("newnewnew01")["status"] == "failed"
        env.later(delay)
        assert env.item("newnewnew01")["status"] == "queued"
    env.finish("newnewnew01", status="failed")
    env.later(5)
    env.later(max(automation.PROCESS_RETRY_DELAYS) * 2)
    item = env.item("newnewnew01")
    assert item["status"] == "failed" and item["retries"] == 2
    assert len(env.jobs()) == 1  # the same job, retried, never a second one


def test_only_hands_off_channels_retry(env):
    publishing_watch(env, mode="ask")
    env.finish("newnewnew01", status="failed")
    env.later(5)
    env.later(max(automation.PROCESS_RETRY_DELAYS) * 2)
    assert env.item("newnewnew01")["status"] == "failed"
    assert env.item("newnewnew01")["retries"] == 0


def test_an_unreachable_woopsocial_is_tried_again_then_asked_about(env):
    publishing_watch(env)
    finished_with_clips(env)
    env.publish_error = Unreachable("Could not reach WoopSocial.")
    env.later(5)
    item = env.item("newnewnew01")
    assert item["publish_state"] == "publishing" and item["publish_attempts"] == 1
    env.later(60)
    assert env.publish_calls == 1  # not before the wait is up
    for _ in range(automation.PUBLISH_START_ATTEMPTS):
        env.later(automation.PUBLISH_RETRY_SECONDS)
    assert env.publish_calls == automation.PUBLISH_START_ATTEMPTS + 1
    assert env.item("newnewnew01")["publish_state"] == "ask"


def test_it_publishes_once_woopsocial_is_back(env):
    publishing_watch(env)
    finished_with_clips(env)
    env.publish_error = Unreachable("503")
    env.later(5)
    env.publish_error = None
    env.later(automation.PUBLISH_RETRY_SECONDS)
    assert len(env.published) == 1
    assert env.item("newnewnew01")["publish_state"] == "done"


def reject_a_post(env, video_id="newnewnew01"):
    def go(d):
        clip = d.clips_for_video(video_id)[0]
        d.record_clip_publish(clip["id"], "youtube", {
            "provider": "woopsocial", "video_id": video_id, "state": "failed",
            "error": "WoopSocial allows 5 YouTube posts a day on your plan.",
        })
    env.run(go)


def test_rejected_posts_are_sent_again_later(env):
    publishing_watch(env)
    finished_with_clips(env)
    env.later(5)
    assert len(env.published) == 1
    reject_a_post(env)
    for delay in automation.DELIVERY_RETRY_DELAYS:
        env.later(5)  # notices the rejection, schedules the re-send
        before = len(env.published)
        env.later(delay)
        assert len(env.published) == before + 1
    env.later(5)
    env.later(max(automation.DELIVERY_RETRY_DELAYS) * 2)
    assert len(env.published) == 1 + len(automation.DELIVERY_RETRY_DELAYS)


def test_nothing_is_sent_again_when_nothing_was_rejected(env):
    publishing_watch(env)
    finished_with_clips(env)
    env.later(5)
    env.later(max(automation.DELIVERY_RETRY_DELAYS) * 2)
    assert len(env.published) == 1


def download(env, video_id="newnewnew01"):
    folder = env.data_dir / "downloads"
    folder.mkdir(exist_ok=True)
    source = folder / f"{video_id}.mp4"
    source.write_bytes(b"several gigabytes")
    return source


def test_the_download_is_deleted_once_its_clips_are_published(env):
    env.client.patch("/automation", json={"delete_sources": True})
    publishing_watch(env)
    source = download(env)
    finished_with_clips(env)
    env.later(5)
    assert not source.exists()
    assert env.item("newnewnew01")["source_freed"] == 1


def test_the_download_is_kept_unless_asked(env):
    publishing_watch(env)
    source = download(env)
    finished_with_clips(env)
    env.later(5)
    assert source.exists()


def test_the_download_is_kept_while_the_clips_wait_to_be_published(env):
    env.client.patch("/automation", json={"delete_sources": True})
    publishing_watch(env, mode="ask")
    source = download(env)
    finished_with_clips(env)
    env.later(5)
    assert source.exists()  # a person may still edit before publishing


def test_only_a_watched_videos_download_is_ever_deleted(env):
    env.client.patch("/automation", json={"delete_sources": True})
    publishing_watch(env, mode="off")
    other = download(env, "somethingelse")
    finished_with_clips(env)
    env.later(5)
    assert other.exists()


def a_project(env, **fields) -> str:
    from kitty_editor import registry

    made = registry.save(env.data_dir, {"id": registry.new_id(), "kind": "clip", "state": "ready", "media": [], **fields})
    return made["id"]


@pytest.mark.parametrize("how", ["video", "media", "spelled", "long", "undo", "layout", "building", "saved"])
def test_the_download_stays_while_an_editor_project_uses_it(env, how):
    """A clip's project can play the download itself, and one on the whole
    video does where the drive has no hard links."""
    import os

    from kitty_editor import registry

    env.client.patch("/automation", json={"delete_sources": True})
    publishing_watch(env)
    source = download(env)
    own = str(env.data_dir / "base.mp4")
    if how == "video":
        project = a_project(env, clock="source", video_file=str(source))
    elif how == "media":            # not made yet: it will be, from this file
        project = a_project(env, kind="video", media=[str(source)])
    elif how == "spelled":
        folder = source.parent.name.upper() if os.name == "nt" else source.parent.name
        project = a_project(env, video_file=f"{source.parent.as_posix()}/../{folder}/{source.name}")
    elif how == "long":
        if os.name != "nt":
            pytest.skip("only Windows writes a path this way")
        project = a_project(env, video_file="\\\\?\\" + str(source))
    elif how == "undo":             # another layout since, and Ctrl+Z in the editor goes back
        project = a_project(env, video_file=own, live={"applied": [{"before": {"video_file": str(source)},
                                                                     "after": {"video_file": own}}]})
    elif how == "layout":           # a new layout that goes in when the project is opened next
        project = a_project(env, video_file=own)
        pending = registry.folder(env.data_dir, project) / "layout" / "pending.json"
        pending.parent.mkdir()
        pending.write_text(json.dumps({"video": str(source), "lanes": []}), encoding="utf-8")
    elif how == "building":
        project = a_project(env, state="building", video_id="newnewnew01")
    else:                           # only the saved project itself still names it
        project = a_project(env, video_file=own)
        folder = registry.folder(env.data_dir, project) / "p" / "Clip"
        folder.mkdir(parents=True)
        (folder / "project.concat").write_text(json.dumps(
            {"concat-project": 1, "media": {"m1": {"path": str(source).replace("\\", "/")}}}), encoding="utf-8")
        registry.update(env.data_dir, project, lambda m: m.update(project_dir=str(folder)))
    finished_with_clips(env)
    env.later(5)
    env.later(60)
    assert source.exists() and env.item("newnewnew01")["source_freed"] == 0
    assert not any("Deleted the download" in e["text"] for e in env.watcher.activity()["events"])
    registry.delete(env.data_dir, project)
    env.later(60)
    assert not source.exists() and env.item("newnewnew01")["source_freed"] == 1
    assert any("Deleted the download" in e["text"] for e in env.watcher.activity()["events"])


def test_a_project_with_its_own_link_to_the_video_does_not_keep_the_download(env):
    """Where the drive has hard links the project keeps its video without the download."""
    import os

    from kitty_editor import registry

    env.client.patch("/automation", json={"delete_sources": True})
    publishing_watch(env)
    source = download(env)
    project = a_project(env, kind="video", media=[str(source)])
    own = registry.folder(env.data_dir, project) / "media" / "Friday stream.mp4"
    own.parent.mkdir()
    try:
        os.link(source, own)
    except OSError:
        pytest.skip("this drive has no hard links")
    registry.update(env.data_dir, project, lambda m: m.update(video_file=str(own)))
    a_project(env, video_file=str(source.with_name("somethingelse.mp4")))
    finished_with_clips(env)
    env.later(5)
    assert not source.exists() and own.read_bytes() == b"several gigabytes"


def test_the_projects_are_read_only_when_a_download_is_about_to_go(env, monkeypatch):
    from kitty_editor import registry

    reads, real = [], registry.list_all
    monkeypatch.setattr(registry, "list_all", lambda data_dir: reads.append(1) or real(data_dir))
    env.client.patch("/automation", json={"delete_sources": True})
    publishing_watch(env)
    download(env)
    env.later(60)
    assert not reads
    finished_with_clips(env)
    env.later(5)
    assert len(reads) == 1
    env.later(60)
    assert len(reads) == 1


def test_a_video_with_no_download_is_not_reported_as_deleted(env):
    env.client.patch("/automation", json={"delete_sources": True})
    publishing_watch(env)
    finished_with_clips(env)
    env.later(5)
    assert env.item("newnewnew01")["source_freed"] == 2


# ---- set up once: schedule, hashtags, per-platform settings -------------------


def test_the_channels_hashtags_time_and_platform_settings_reach_the_publish(env):
    publishing_watch(
        env, hashtags=["#creatorname", "#twitch"], ai_hashtags=False, day_start="09:00",
        overrides={"tiktok": {"privacyLevel": "SELF_ONLY", "allowDuet": False}},
    )
    finished_with_clips(env)
    env.later(5)
    sent = env.published[0]
    assert sent["lead_hashtags"] == ["#creatorname", "#twitch"]
    assert sent["ai_hashtags"] is False
    assert sent["day_start"] == "09:00"
    assert sent["overrides"]["tiktok"] == {"privacyLevel": "SELF_ONLY", "allowDuet": False}


def test_a_first_post_time_that_is_not_a_time_is_refused(env):
    watch = watched(env)
    response = env.client.patch(f"/automation/watches/{watch['id']}",
                                json={"publish": {"mode": "auto", "day_start": "25:00"}})
    assert response.status_code == 422


def test_the_preview_shows_the_slots_that_would_be_used(env):
    from datetime import datetime

    got = env.client.get("/automation/slots",
                         params={"per_day": 2, "gap_hours": 1, "day_start": "09:00", "count": 3})
    assert got.status_code == 200
    times = [datetime.fromisoformat(t).astimezone() for t in got.json()["times"]]
    assert [(t.hour, t.minute) for t in times] == [(9, 0), (10, 0), (9, 0)]
    assert got.json()["already_scheduled"] == 0


def test_a_schedule_that_cannot_fit_in_a_day_is_explained(env):
    got = env.client.get("/automation/slots", params={"per_day": 10, "gap_hours": 3})
    assert got.status_code == 400


def test_only_the_best_clips_are_posted_when_asked(env):
    publishing_watch(env, max_posts=2)
    finished_with_clips(env, n=4)  # scores 90, 89, 88, 87
    env.later(5)
    best = env.run(lambda d: [int(c["id"]) for c in d.clips_for_video("newnewnew01")][:2])
    assert env.published[0]["clip_ids"] == best


def test_every_clip_is_posted_by_default(env):
    publishing_watch(env)
    finished_with_clips(env, n=4)
    env.later(5)
    assert len(env.published[0]["clip_ids"]) == 4


def test_a_retry_of_rejected_posts_stays_within_the_best_clips(env):
    publishing_watch(env, max_posts=1)
    finished_with_clips(env, n=3)
    env.later(5)
    reject_a_post(env)
    env.later(5)
    env.later(automation.DELIVERY_RETRY_DELAYS[0])
    assert all(len(p["clip_ids"]) == 1 for p in env.published)


def test_the_whole_schedule_is_saved_when_the_channel_is_added(env):
    env.feed.listings[UC] = []
    response = env.client.post("/automation/watches", json={
        "platform": "youtube", "channel": UC,
        "publish": {"mode": "auto", "platforms": ["youtube"], "max_posts": 3, "per_day": 2,
                    "gap_hours": 3, "day_start": "18:00", "hashtags": ["creatorname", "twitch"],
                    "ai_hashtags": False},
    })
    publish = response.json()["publish"]
    assert (publish["max_posts"], publish["per_day"], publish["gap_hours"], publish["day_start"])         == (3, 2, 3, "18:00")
    assert publish["hashtags"] == ["creatorname", "twitch"] and publish["ai_hashtags"] is False



# ---- the live panel -------------------------------------------------------------


def activity(env):
    return env.client.get("/automation/activity").json()


def test_the_panel_says_it_is_watching(env):
    watched(env)
    got = activity(env)
    assert got["now"]["state"] == "watching"
    assert got["now"]["text"] == "Watching 1 channel"
    assert got["watching"] == 1 and got["next_check_at"] > 0


def test_the_panel_says_when_it_is_off(tmp_path):
    e = Env(tmp_path)
    assert activity(e)["now"]["state"] == "off"


def test_each_step_is_told_as_it_happens(env):
    publishing_watch(env)  # adds, baselines, then finds newnewnew01 and queues it
    finished_with_clips(env)
    env.later(5)
    texts = [e["text"] for e in reversed(activity(env)["events"])]
    assert any(t.startswith("Now watching") for t in texts)
    assert any("New video on" in t and "Video newnewnew01" in t for t in texts)
    assert any(t.startswith("Queued") for t in texts)
    assert any(t.startswith("Scheduled 3 clip(s)") for t in texts)


def test_a_video_being_clipped_shows_as_the_current_work(env):
    publishing_watch(env)
    env.run(lambda d: d.claim_next_job())  # the worker picks it up
    now = activity(env)["now"]
    assert now["state"] == "busy" and now["text"].startswith("Making clips of")
    assert now["progress"] == {"fraction": 0.5}


def test_a_post_going_live_is_announced(env):
    publishing_watch(env)
    finished_with_clips(env)
    env.later(5)

    def land(d):
        clip = d.clips_for_video("newnewnew01")[0]
        d.record_clip_publish(clip["id"], "youtube", {
            "provider": "woopsocial", "video_id": "newnewnew01", "state": "published"})
    env.run(land)
    env.later(5)
    assert activity(env)["events"][0]["text"].endswith("to YouTube")


def test_a_check_that_finds_nothing_still_says_so(env):
    watched(env)
    env.later()
    assert activity(env)["events"][0]["text"] == f"Checked Channel {UC}: nothing new"


def test_post_right_away_sends_without_a_schedule(env):
    publishing_watch(env, spread=False, max_posts=1, day_start="09:00")
    finished_with_clips(env)
    env.later(5)
    sent = env.published[0]
    assert sent["per_day"] == 0 and sent["day_start"] == ""
    assert len(sent["clip_ids"]) == 1


def test_spacing_is_the_default(env):
    publishing_watch(env)
    finished_with_clips(env)
    env.later(5)
    assert env.published[0]["per_day"] == 3


def test_clips_sent_right_away_are_told_as_sent_now(env):
    publishing_watch(env, spread=False, max_posts=1)
    finished_with_clips(env)
    env.later(5)
    texts = [e["text"] for e in activity(env)["events"]]
    assert any(t.startswith("Sent 1 clip(s)") and t.endswith("now.") for t in texts)


def test_a_found_video_links_to_itself(env):
    publishing_watch(env)
    found = next(e for e in activity(env)["events"] if e["kind"] == "found")
    assert found["url"] == "https://www.youtube.com/watch?v=newnewnew01"


def test_a_post_going_live_links_to_the_post(env):
    publishing_watch(env)
    finished_with_clips(env)
    env.later(5)

    def land(d):
        clip = d.clips_for_video("newnewnew01")[0]
        d.record_clip_publish(clip["id"], "youtube", {
            "provider": "woopsocial", "video_id": "newnewnew01", "state": "published",
            "post_url": "https://www.youtube.com/watch?v=posted0001"})
    env.run(land)
    env.later(5)
    assert activity(env)["events"][0]["url"] == "https://www.youtube.com/watch?v=posted0001"


def test_a_post_is_announced_once_even_after_its_clip_is_re_rendered(env):
    """Applying edits gives the clip a new id and its posts follow it there
    (StateDB.follow_clip_id). The post is the same one, so it is not
    announced as going live a second time."""
    publishing_watch(env)
    finished_with_clips(env)
    env.later(5)

    def land(d):
        clip = d.clips_for_video("newnewnew01")[0]
        d.record_clip_publish(clip["id"], "youtube", {
            "provider": "woopsocial", "video_id": "newnewnew01", "start_s": clip["start_s"],
            "end_s": clip["end_s"], "state": "published",
            "post_url": "https://www.youtube.com/watch?v=posted0001"})
        return clip["id"], clip["start_s"], clip["end_s"]
    old_id, start, end = env.run(land)
    env.later(5)

    def rerender(d):
        d.conn.execute("DELETE FROM clips WHERE id = ?", (old_id,))
        d.conn.commit()
        new_id = d.add_clip("newnewnew01", start + 1, end, 90, "hook 0")
        d.follow_clip_id(old_id, new_id)
    env.run(rerender)
    env.later(5)

    posted = [e for e in activity(env)["events"] if e["text"].startswith("Posted ")]
    assert len(posted) == 1


# ---- only full videos and finished streams -----------------------------------


def short(vid):
    video = yt(vid)
    video.url = f"https://www.youtube.com/shorts/{vid}"
    video.short = True
    return video


def test_shorts_are_never_listed_or_clipped(env):
    watched(env, short("shortshort1"), yt("aaaaaaaaaaa"))
    env.feed.listings[UC].insert(0, short("shortshort2"))
    env.later()
    ids = {i["video_id"] for i in env.items()}
    assert ids == {"aaaaaaaaaaa"}
    assert env.jobs() == []


def test_shorts_listed_before_this_are_cleared_once(tmp_path):
    path = tmp_path / "state.db"
    d = StateDB(path)
    d.conn.execute("DELETE FROM app_state WHERE key = 'watch_shorts_cleared'")
    d.insert_watch("youtube", UC, name="x")
    d.insert_watch_item("s1", watch_id=1, url="https://www.youtube.com/shorts/s1", state="baseline")
    d.insert_watch_item("s2", watch_id=1, url="https://www.youtube.com/watch?v=s2",
                        state="skipped", reason="Shorter than 3 minutes.")
    d.insert_watch_item("v1", watch_id=1, url="https://www.youtube.com/watch?v=v1", state="baseline")
    d.close()
    d = StateDB(path)
    assert d.watch_item_ids() == {"v1"}
    # Once: a video skipped for length after this stays recorded.
    d.insert_watch_item("s3", watch_id=1, url="https://www.youtube.com/watch?v=s3",
                        state="skipped", reason="Shorter than 5 minutes.")
    d.close()
    d = StateDB(path)
    assert d.watch_item_ids() == {"v1", "s3"}
    d.close()


def test_the_clip_settings_chosen_at_add_reach_every_job(env):
    env.feed.listings[UC] = []
    response = env.client.post("/automation/watches", json={
        "platform": "youtube", "channel": UC,
        "options": {"captions": False, "podcast": True}, "preset": "standard",
    })
    assert response.json()["options"] == {"captions": False, "podcast": True}
    env.watcher.tick()
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    payload = json.loads(env.jobs()[0]["payload"])
    assert payload["captions"] is False and payload["podcast"] is True


# ---- the creator it learns about --------------------------------------------


NAME = f"Channel {UC}"  # what FakeFeed calls the channel


def creator_rows(env):
    return env.run(lambda d: [dict(r) for r in d.conn.execute(
        "SELECT c.creator_id, c.display_name, a.platform FROM creators c"
        " JOIN platform_accounts a ON a.creator_id = c.creator_id")])


def learned(env, video_id, n, creator_id):
    """What the pipeline's learning pass stores: facts from this video."""
    def go(d):
        for i in range(n):
            d.conn.execute(
                "INSERT INTO creator_knowledge (creator_id, knowledge_type, information,"
                " source_video, created_at) VALUES (?, 'topic', ?, ?, '')",
                (creator_id, f"fact {i}", video_id))
        d.conn.commit()
    env.run(go)


def learned_lines(env):
    events = env.client.get("/automation/activity").json()["events"]
    return [e["text"] for e in events if e["kind"] == "learned"]


def test_adding_a_channel_makes_its_creator_profile_at_once(env):
    watch = env.add()
    rows = creator_rows(env)
    assert [(r["display_name"], r["platform"]) for r in rows] == [(NAME, "youtube")]
    assert watch["creator"] == {"id": rows[0]["creator_id"], "name": NAME,
                                "learning": True, "videos": 0, "facts": 0}


def test_a_channel_known_only_by_its_id_gets_no_profile(env):
    env.feed.resolve = lambda platform, text: Channel(platform, text, text)
    assert env.add()["creator"] is None
    assert creator_rows(env) == []


def test_a_watched_video_learns_into_the_watchs_creator(env):
    from creator import identity

    creator_id = watched(env)["creator"]["id"]
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    tagged = env.run(lambda d: d.conn.execute(
        "SELECT creator_id FROM videos WHERE video_id = 'newnewnew01'").fetchone()[0])
    assert tagged == creator_id
    # The pipeline tags by what the download calls the channel, and keeps this.
    assert env.run(lambda d: identity.tag_video(d, "newnewnew01", "Something Else")) == creator_id
    # A video of the channel clipped by hand, its name in another case, joins it too.
    assert env.run(lambda d: identity.resolve(d, "byhand00001", NAME.upper())) == creator_id
    assert len(creator_rows(env)) == 1


def test_the_live_panel_says_what_a_video_taught_it_once(env):
    watch = publishing_watch(env, mode="ask")
    learned(env, "newnewnew01", 3, watch["creator"]["id"])
    finished_with_clips(env)
    env.later(5)
    env.later(5)
    assert learned_lines(env) == [
        f"Learned 3 new things about {NAME} from “Video newnewnew01”"]
    card = env.client.get("/automation/watches").json()[0]["creator"]
    assert (card["videos"], card["facts"]) == (1, 3)


def test_a_video_that_taught_nothing_says_nothing(env):
    publishing_watch(env, mode="ask")
    finished_with_clips(env)
    env.later(5)
    assert learned_lines(env) == []



# ---- Vertical Live watches ---------------------------------------------------------


def test_a_vertical_live_watch_skips_videos_with_no_vertical_version(env):
    watch = watched(env)
    env.client.patch(f"/automation/watches/{watch['id']}", json={"options": {"vertical_live": True}})
    env.feed.listings[UC] = [yt("landscape01"), yt("portrait001")]
    env.feed.ready["https://www.youtube.com/watch?v=landscape01"] = Readiness(
        "ready", duration=3600, orientation="horizontal")
    env.feed.ready["https://www.youtube.com/watch?v=portrait001"] = Readiness(
        "ready", duration=3600, orientation="vertical")
    env.later()
    jobs = env.jobs()
    assert [j["video_id"] for j in jobs] == ["portrait001"]
    assert json.loads(jobs[0]["payload"])["vertical_live"] is True
    skipped = env.item("landscape01")
    assert skipped["status"] == "skipped" and "No vertical version" in skipped["reason"]


def test_without_the_toggle_a_landscape_video_is_clipped_as_before(env):
    watched(env)
    env.feed.listings[UC] = [yt("landscape01")]
    env.feed.ready["https://www.youtube.com/watch?v=landscape01"] = Readiness(
        "ready", duration=3600, orientation="horizontal")
    env.later()
    payload = json.loads(env.jobs()[0]["payload"])
    assert "vertical_live" not in payload


def test_clip_this_on_a_skipped_landscape_video_runs_it_the_standard_way(env):
    watch = watched(env)
    env.client.patch(f"/automation/watches/{watch['id']}", json={"options": {"vertical_live": True}})
    env.feed.listings[UC] = [yt("landscape01")]
    env.feed.ready["https://www.youtube.com/watch?v=landscape01"] = Readiness(
        "ready", duration=3600, orientation="horizontal")
    env.later()
    item = env.item("landscape01")
    assert item["status"] == "skipped"
    assert env.client.post(f"/automation/items/{item['id']}/queue").status_code == 200
    env.watcher.tick()
    payload = json.loads(env.jobs()[0]["payload"])
    assert payload["origin"] == "manual" and "vertical_live" not in payload


def test_a_gaming_watch_queues_its_videos_as_gaming(env):
    watch = watched(env)
    env.client.patch(f"/automation/watches/{watch['id']}", json={"options": {"gaming": True}})
    env.feed.listings[UC] = [yt("landscape01")]
    env.feed.ready["https://www.youtube.com/watch?v=landscape01"] = Readiness(
        "ready", duration=3600, orientation="horizontal")
    env.later()
    assert json.loads(env.jobs()[0]["payload"])["gaming"] is True


def test_a_watch_with_gaming_and_another_layout_mode_keeps_the_other():
    watch = {"options": json.dumps({"gaming": True, "podcast": True})}
    payload = automation.job_payload(watch, "https://www.youtube.com/watch?v=x")
    assert payload["podcast"] is True and "gaming" not in payload


def test_a_videos_shape_is_read_from_its_formats():
    from sources.channel_feed import _orientation

    assert _orientation({"formats": [{"width": 1920, "height": 1080}, {"width": 1080, "height": 1920}]}) == "vertical"
    assert _orientation({"formats": [{"width": 1920, "height": 1080}, {"vcodec": "none"}]}) == "horizontal"
    assert _orientation({"width": 720, "height": 1280}) == "vertical"
    assert _orientation({}) == ""


# ---- Rate & understand -----------------------------------------------------------
# A watch can choose Marketplace plugins to rate or understand its videos' moments
# (plugins/steps.py). When one this job chose didn't run, the clips wait for a person.

STEPPER = Path(__file__).resolve().parent / "fixtures" / "plugins" / "stepper"
RATER = {"id": "example-dev/quarkbloom-rater"}


def _step(**changes) -> dict:
    """One entry of a video outcome's `steps`, as plugins/steps.after_finding reports it."""
    entry = {"plugin": "example-dev/quarkbloom-rater", "version": "1.0.0", "name": "Quarkbloom Rater",
             "steps": ["rate"], "ok": True, "given": 3, "noted": 0, "rated": 3, "set_aside": 0}
    entry.update(changes)
    return entry


FAILED = {"clips": 3, "candidates": 3, "min_score": 55,
          "steps": [_step(ok=False, rated=0, error="It isn't installed any more.")]}


def _real_options(data_dir):
    """A watch's options checked as the app checks them (server/api.py), with
    plugins installed in `data_dir`."""
    api = pytest.importorskip("server.api")
    return lambda raw: api._process_options(api.JobPatch(**raw), data_dir=data_dir)


def stepped_watch(env, mode="auto", options=None, **publish):
    """A watch publishing with `mode` whose options choose a rater (unless
    `options` says otherwise), once it has queued newnewnew01."""
    watch = watched(env)
    env.client.patch(f"/automation/watches/{watch['id']}", json={
        "publish": {"mode": mode, "platforms": ["youtube"], **publish},
        "options": {"rate": [RATER]} if options is None else options})
    env.feed.listings[UC] = [yt("newnewnew01")]
    env.later()
    return watch


def set_outcome(env, outcome, video_id="newnewnew01"):
    env.run(lambda d: d.set_outcome(video_id, outcome))


def feed_lines(env) -> list[str]:
    return [e["text"] for e in activity(env)["events"]]


def test_watch_options_accept_steps_and_drop_them_beside_longform(tmp_path, install_plugin):
    data_dir = tmp_path / "data"
    install_plugin(data_dir, STEPPER)
    e = Env(tmp_path, options_from=_real_options(data_dir))
    e.enable()
    e.feed.listings[UC] = []
    steps = {"rate": [{"id": "fixture-dev/stepper", "settings": {"scores": "*=+5"}}],
             "understand": [{"id": "fixture-dev/stepper"}]}
    response = e.client.post("/automation/watches", json={
        "platform": "youtube", "channel": UC, "preset": "highlights",
        "options": {"rate": {"id": "fixture-dev/stepper", "settings": {"scores": "*=+5"}},
                    "understand": "fixture-dev/stepper"}})
    assert response.status_code == 200 and response.json()["options"] == steps  # checked and kept
    watch_id = response.json()["id"]
    e.watcher.tick()
    e.feed.listings[UC] = [yt("newnewnew01")]
    e.later()
    payload = json.loads(e.jobs()[0]["payload"])
    assert payload["longform"] == {"mode": "highlights"} and not {"rate", "understand"} & set(payload)
    # Kept in the watch, so a preset that makes Shorts hands them over again.
    assert e.client.patch(f"/automation/watches/{watch_id}", json={"preset": "standard"}).status_code == 200
    e.feed.listings[UC] = [yt("newnewnew02"), yt("newnewnew01")]
    e.later()
    payload = json.loads(next(j for j in e.jobs() if j["video_id"] == "newnewnew02")["payload"])
    assert payload["rate"] == steps["rate"] and payload["understand"] == steps["understand"]
    # Longform written into the options themselves drops them too; the modes that
    # pick moments their own way, and a pipeline, keep them.
    for options, kept in (({"longform": {"mode": "short_clips", "shorts": True}}, False),
                          ({"sport": {"name": "soccer"}}, True), ({"gaming_scoring": True}, True),
                          ({"pipeline": {"id": "fixture-dev/echo"}}, True)):
        payload = automation.job_payload({"options": json.dumps({**steps, **options})}, yt("x").url)
        assert ("rate" in payload and "understand" in payload) is kept, options
    # One that isn't installed is refused when the watch is saved, in the job's words.
    response = e.client.patch(f"/automation/watches/{watch_id}", json={"options": {"rate": "fixture-dev/missing"}})
    assert response.status_code == 400
    assert response.json()["detail"] == "rate[0]: the pipeline fixture-dev/missing isn't installed"


@pytest.mark.parametrize("mode", ["auto", "ask"])
def test_a_chosen_step_that_failed_says_nothing_about_clips_that_dont_exist(env, mode):
    stepped_watch(env, mode=mode)
    env.finish("newnewnew01")
    set_outcome(env, FAILED)
    env.later(5)
    env.later(5)
    item = env.item("newnewnew01")
    assert "made these clips" not in (item["publish_error"] or "") and env.published == []
    assert not any("are ready" in line for line in feed_lines(env))


def test_auto_mode_holds_clips_when_a_chosen_step_failed(env):
    stepped_watch(env)
    finished_with_clips(env)
    set_outcome(env, FAILED)
    env.later(5)
    env.later(5)
    assert env.publish_calls == 0 and env.published == []
    item = env.item("newnewnew01")
    assert item["publish_state"] == "ask"
    assert item["publish_error"] == (
        "Clips Kitty made these clips without Quarkbloom Rater, so they weren't posted automatically. "
        "Check them and publish, or turn off Rate & understand in this channel's settings.")
    assert ("Clips of “Video newnewnew01” are ready, but Clips Kitty made them without Quarkbloom "
            "Rater, so they weren't posted automatically.") in feed_lines(env)
    # A person's go-ahead sends them.
    assert env.client.post(f"/automation/items/{item['id']}/publish").status_code == 200
    env.later(5)
    assert len(env.published) == 1 and env.item("newnewnew01")["publish_state"] == "done"


def test_ask_mode_says_a_chosen_step_failed(env):
    stepped_watch(env, mode="ask", options={"understand": [RATER], "rate": [RATER]})
    finished_with_clips(env)
    set_outcome(env, {**FAILED, "steps": [_step(name="Quarkbloom Notes", steps=["understand"], ok=False),
                                          _step(ok=False)]})
    env.later(5)
    item = env.item("newnewnew01")
    assert item["publish_state"] == "ask" and env.published == []
    assert item["publish_error"] == ("Clips Kitty made these clips without Quarkbloom Notes, Quarkbloom Rater. "
                                     "Check them before you publish.")
    assert "Clips of “Video newnewnew01” are ready. Waiting for you to publish them." in feed_lines(env)
    env.client.post(f"/automation/items/{item['id']}/publish")
    env.later(5)
    item = env.item("newnewnew01")
    assert len(env.published) == 1 and (item["publish_state"], item["publish_error"]) == ("done", "")


def test_a_watch_without_steps_is_never_held_by_an_old_outcome(env):
    stepped_watch(env, options={"captions": False})
    finished_with_clips(env)
    set_outcome(env, FAILED)  # left by an earlier run of the video that had a rater
    env.later(5)
    assert len(env.published) == 1
    item = env.item("newnewnew01")
    assert (item["publish_state"], item["publish_error"]) == ("done", "")


def test_auto_mode_posts_the_best_rated_first(env):
    stepped_watch(env, max_posts=2)
    env.finish("newnewnew01")

    def clips(d):
        # (start, the score it was found with, the rater's score or None)
        for start, found, rated in ((0.0, 90, 40), (10.0, 70, 95), (20.0, 80, None), (30.0, 75, 85)):
            scores = {"text": found}
            if rated is not None:
                scores.update(found_score=found, plugin_ratings=[
                    {"plugin": RATER["id"], "version": "1.0.0", "name": "Quarkbloom Rater",
                     "score": rated, "reason": "the caster called a big play"}])
            d.add_clip("newnewnew01", start, start + 8, found if rated is None else rated, f"hook {start:g}",
                       scores=json.dumps(scores))
        return {c["start_s"]: int(c["id"]) for c in d.clips_for_video("newnewnew01")}

    ids = env.run(clips)
    set_outcome(env, {"clips": 4, "steps": [_step(rated=3)]})
    env.later(5)
    assert env.published[0]["clip_ids"] == [ids[10.0], ids[30.0]]


def test_no_clips_after_a_rater_says_so(env):
    stepped_watch(env)
    env.finish("newnewnew01")
    set_outcome(env, {"clips": 0, "candidates": 3, "best_score": 30, "min_score": 55, "rejected": {"below_min_score": 3},
                      "rated_out": 3, "cause": "rated_out", "steps": [_step(rated=3, set_aside=3)]})
    env.later(5)
    item = env.item("newnewnew01")
    assert env.published == [] and item["publish_state"] == "done"
    assert item["publish_error"] == ("Quarkbloom Rater rated every moment under the minimum score (55), "
                                     "so there were no clips to publish.")


def _windows(env) -> dict:
    return env.run(lambda d: {c["start_s"]: int(c["id"]) for c in d.clips_for_video("newnewnew01")})


def _rescore(env, scores: dict):
    """What a forced re-run with a rater does to the score column (core/pipeline._register_clip)."""
    def go(d):
        for start, score in scores.items():
            d.conn.execute("UPDATE clips SET score = ? WHERE video_id = 'newnewnew01' AND start_s = ?",
                           (score, start))
        d.conn.commit()
    env.run(go)


def _reject(env, clip_id):
    env.run(lambda d: d.record_clip_publish(clip_id, "youtube", {
        "provider": "woopsocial", "video_id": "newnewnew01", "state": "failed",
        "error": "WoopSocial allows 5 YouTube posts a day on your plan."}))


def test_a_resend_sends_only_the_clips_chosen_the_first_time(env):
    stepped_watch(env, max_posts=2)
    finished_with_clips(env, n=3)  # scores 90, 89, 88 at 0 s, 10 s and 20 s
    set_outcome(env, {"clips": 3, "steps": [_step()]})
    ids = _windows(env)
    # The first publish can't start, and is tried again after a forced re-run changed the scores.
    env.publish_error = Unreachable("Could not reach WoopSocial.")
    env.later(5)
    _rescore(env, {20.0: 99, 0.0: 10})
    env.publish_error = None
    env.later(automation.PUBLISH_RETRY_SECONDS)
    chosen = [ids[10.0], ids[0.0]]  # the best two when it was first published, in today's order
    assert [p["clip_ids"] for p in env.published] == [chosen]
    # The re-send of a rejected post, and Retry failed, keep that choice.
    _reject(env, ids[10.0])
    env.later(5)
    env.later(automation.DELIVERY_RETRY_DELAYS[0])
    assert len(env.published) == 2 and env.published[1]["clip_ids"] == chosen
    env.client.post(f"/automation/items/{env.item('newnewnew01')['id']}/publish")
    env.later(5)
    assert len(env.published) == 3 and env.published[2]["clip_ids"] == chosen


def test_an_item_published_before_this_change_keeps_todays_choice(env):
    stepped_watch(env, max_posts=2)
    finished_with_clips(env, n=3)
    set_outcome(env, {"clips": 3, "steps": [_step()]})
    env.later(5)
    ids = _windows(env)
    assert env.published[0]["clip_ids"] == [ids[0.0], ids[10.0]]
    item = env.item("newnewnew01")
    env.run(lambda d: d.set_watch_item(item["id"], chosen_clips=""))  # as an item published before it was kept
    _rescore(env, {20.0: 99})
    env.client.post(f"/automation/items/{item['id']}/publish")
    env.later(5)
    assert env.published[1]["clip_ids"] == [ids[20.0], ids[0.0]]  # the best two now, as before this change


def _trim(env, monkeypatch, clip_id, start) -> int:
    """Trim a clip in the editor: the real re-render job (server/jobs.py
    _rerender_clip), with the render itself stood in for. The clip comes back
    with a new id and a new window. Returns the new id."""
    pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    from types import SimpleNamespace

    from core import pipeline
    from server.jobs import Worker

    for folder, name, data in (("downloads", "newnewnew01.mp4", b"source"),
                               ("transcripts", "newnewnew01.json", b'{"segments": []}')):
        (env.data_dir / folder).mkdir(exist_ok=True)
        (env.data_dir / folder / name).write_bytes(data)

    def render(_source, _candidate, _segments, clip_dir, _config, render_opts, _lang):
        clip_dir.mkdir(parents=True, exist_ok=True)
        (clip_dir / "clip.mp4").write_bytes(b"clip")
        return clip_dir / "clip.mp4", json.dumps(render_opts)

    monkeypatch.setattr(pipeline, "_render_files", render)
    job = SimpleNamespace(config={"paths": {"data_dir": str(env.data_dir)}, "clips": {"outro": False}})
    env.run(lambda d: Worker._rerender_clip(job, d, {"clip_id": clip_id, "start": start}))
    return _windows(env)[start]


@pytest.mark.parametrize("max_posts", [0, 1])
def test_a_clip_trimmed_after_its_post_was_rejected_is_sent_again(env, monkeypatch, max_posts):
    """No rate or understand here: a re-send keeps the first publish's clips,
    and a clip the creator trimmed since is still one of them."""
    publishing_watch(env, max_posts=max_posts)
    finished_with_clips(env, n=3)  # scores 90, 89, 88 at 0 s, 10 s and 20 s
    env.later(5)
    ids = _windows(env)
    first = [ids[0.0], ids[10.0], ids[20.0]][: max_posts or 3]
    assert [p["clip_ids"] for p in env.published] == [first]
    reject_a_post(env)  # the best clip's YouTube post
    trimmed = _trim(env, monkeypatch, ids[0.0], 1.0)
    env.later(5)
    env.later(automation.DELIVERY_RETRY_DELAYS[0])
    # The trimmed clip goes out again; the others are passed over by
    # publish_clips(once=True) as already sent, as before the choice was kept.
    assert env.published[1]["clip_ids"] == [trimmed, ids[10.0], ids[20.0]][: max_posts or 3]
    item = env.item("newnewnew01")
    assert (item["publish_state"], item["publish_error"]) == ("done", "")
    assert json.loads(env.run(lambda d: d.get_watch_item(item["id"])["chosen_clips"]))[0] == [1.0, 8.0]


def test_a_resend_whose_chosen_clips_were_deleted_says_so(env):
    publishing_watch(env, max_posts=1)
    finished_with_clips(env, n=3)
    env.later(5)
    ids = _windows(env)
    assert env.published[0]["clip_ids"] == [ids[0.0]]
    reject_a_post(env)
    env.run(lambda d: d.delete_clip(ids[0.0]))
    env.later(5)
    env.later(automation.DELIVERY_RETRY_DELAYS[0])
    assert len(env.published) == 1  # never one the first publish didn't choose
    item = env.item("newnewnew01")
    assert item["publish_state"] == "done"
    assert item["publish_error"] == ("The clips chosen when this video was first published aren't there "
                                     "any more, so there was nothing to send.")


def test_a_watch_keeps_its_rater_through_an_autosave(tmp_path, install_plugin):
    data_dir = tmp_path / "data"
    install_plugin(data_dir, STEPPER)
    e = Env(tmp_path, options_from=_real_options(data_dir))
    e.enable()
    watch = watched(e)
    kept = {"rate": [{"id": "fixture-dev/stepper", "settings": {"scores": "*=+5"}}],
            "understand": [{"id": "fixture-dev/stepper"}]}
    response = e.client.patch(f"/automation/watches/{watch['id']}", json={"options": {**kept, "captions": False}})
    assert response.status_code == 200 and response.json()["options"] == {**kept, "captions": False}
    # The watch editor saves every option it shows, sending the kept ones back as they were.
    response = e.client.patch(f"/automation/watches/{watch['id']}",
                              json={"options": {**kept, "captions": True}, "publish": {"mode": "ask"}})
    assert response.status_code == 200 and response.json()["options"] == {**kept, "captions": True}
    e.feed.listings[UC] = [yt("newnewnew01")]
    e.later()
    payload = json.loads(e.jobs()[0]["payload"])
    assert payload["rate"] == kept["rate"] and payload["understand"] == kept["understand"]
    # Options sent without them replace the watch's: that is how they are turned off.
    response = e.client.patch(f"/automation/watches/{watch['id']}", json={"options": {"captions": True}})
    assert response.json()["options"] == {"captions": True}


# ---- Kick's new video ids -----------------------------------------------------
#
# In December 2026 Kick gave every video a new id (uuid version 7 for version
# 4), and the watch now reads the new ones. A watch made before that must not
# take its whole listing for new videos and clip its last 15 streams at once.


def kick(uuid, start, title=None):
    return NewSourceVideo("kick", "streamer", f"kick_{uuid.lower()}",
                          f"https://kick.com/streamer/videos/{uuid}", title or f"Stream {uuid[:4]}",
                          START + start * 3600)


OLD_A = "aaaaaaaa-1111-4111-8111-111111111111"
OLD_B = "bbbbbbbb-2222-4222-8222-222222222222"
OLD_C = "cccccccc-3333-4333-8333-333333333333"
NEW_A = "01aaaaaa-1111-7111-8111-111111111111"
NEW_B = "01bbbbbb-2222-7222-8222-222222222222"
NEW_C = "01cccccc-3333-7333-8333-333333333333"
NEW_D = "01dddddd-4444-7444-8444-444444444444"
NEW_E = "01eeeeee-5555-7555-8555-555555555555"


def test_kick_new_ids_do_not_queue_what_the_watch_already_saw(env):
    env.feed.listings["streamer"] = [kick(OLD_B, -200), kick(OLD_A, -300)]
    env.add("streamer", platform="kick")
    env.watcher.tick()
    # A stream found under its old id, still waiting (Kick answers 405/404 for it).
    old_c = kick(OLD_C, -100)
    env.feed.ready[old_c.url] = Readiness("not_yet", "HTTP Error 405: Method Not Allowed")
    env.feed.listings["streamer"] = [old_c, kick(OLD_B, -200), kick(OLD_A, -300)]
    env.later()
    assert env.item(f"kick_{OLD_C}")["status"] == "waiting_for_video"

    # Kick switches ids. The same streams (same start times), one older stream
    # the old listing never showed, and one stream that is really new.
    env.feed.listings["streamer"] = [kick(NEW_D, 0), kick(NEW_C, -100), kick(NEW_B, -200 + 1 / 60),
                                     kick(NEW_E, -250), kick(NEW_A, -300)]
    env.later()

    assert sorted(j["video_id"] for j in env.jobs()) == [f"kick_{NEW_C}", f"kick_{NEW_D}"]
    for vid in (NEW_A, NEW_B, NEW_E):
        item = env.item(f"kick_{vid}")
        assert item["status"] == "earlier"
        assert item["reason"] == automation._KICK_SEEN
    old = env.item(f"kick_{OLD_C}")
    assert old["status"] == "skipped" and old["reason"] == automation._KICK_RELINKED

    # From then on it is an ordinary watch: a new stream is new.
    env.feed.listings["streamer"].insert(0, kick("01ffffff-6666-7666-8666-666666666666", 100))
    env.later()
    assert len(env.jobs()) == 3


def test_a_kick_stream_whose_start_time_moved_a_little_is_not_clipped_twice(env):
    # The two listings may not agree to the second on when a stream started.
    env.feed.listings["streamer"] = [kick(OLD_A, -300)]
    env.add("streamer", platform="kick")
    env.watcher.tick()
    old_b = kick(OLD_B, -100)
    env.feed.ready[old_b.url] = Readiness("not_yet", "HTTP Error 405: Method Not Allowed")
    env.feed.listings["streamer"] = [old_b, kick(OLD_A, -300)]
    env.later()
    assert env.item(f"kick_{OLD_B}")["status"] == "waiting_for_video"

    env.feed.listings["streamer"] = [kick(NEW_B, -100 + 10 / 60), kick(NEW_A, -300 - 5 / 60)]
    env.later()
    assert [j["video_id"] for j in env.jobs()] == [f"kick_{NEW_B}"]
    assert env.item(f"kick_{NEW_A}")["status"] == "earlier"
    assert env.item(f"kick_{OLD_B}")["reason"] == automation._KICK_RELINKED


def test_a_kick_watch_with_only_new_ids_is_unchanged(env):
    env.feed.listings["streamer"] = [kick(NEW_B, -200), kick(NEW_A, -300)]
    env.add("streamer", platform="kick")
    env.watcher.tick()
    assert env.jobs() == []
    env.feed.listings["streamer"].insert(0, kick(NEW_C, -100))
    env.later()
    assert [j["video_id"] for j in env.jobs()] == [f"kick_{NEW_C}"]


def test_old_and_new_kick_ids_are_told_apart():
    assert automation._kick_old_id(f"kick_{OLD_A}")
    assert not automation._kick_old_id(f"kick_{NEW_A}")
    assert not automation._kick_old_id("tw_2882100152")
    assert not automation._kick_old_id("aaaaaaaaaaa")
