"""Publishing that nobody is watching must never post a clip twice.

WoopSocial has no idempotency key, so a watched channel's clips go out through
publish_clips(once=True): anything already sent or on its way is skipped, each
send is written down as "sending" before any request, tagged with its media as
soon as the upload lands, and reconcile_sending settles a send the app stopped
in the middle of. A person pressing Publish (once=False) is unaffected.
"""

from pathlib import Path

import pytest
from fakes.woop_accounts import AccountsOnly

from core.state import StateDB
from publish import woopsocial as ws
from publish.errors import PublishError
from publish.uploadpost import FanOutResult, PlatformOutcome
from server import woopsocial_service as service


class Crash(Exception):
    """The app stopping, as far as publish_clips can tell."""


class FakeWoop:
    """Stands in for WoopSocialPublisher and remembers every post it made."""

    def __init__(self):
        self.posts: list[dict] = []
        self.outcome: dict[str, str] = {}   # platform -> state to report
        self.fail_before_upload: PublishError | None = None
        self.fail_after_upload: Exception | None = None
        self.crash_after_create = False

    def install(self, monkeypatch):
        fake = self

        class Publisher:
            def __init__(self, client, project_id):
                pass

            def start(self, video, *, platforms, title, text, scheduled_for="",
                      overrides=None, on_media=None, accounts=None):
                if fake.fail_before_upload:
                    raise fake.fail_before_upload
                media = f"m{len(fake.posts) + 1}"
                if on_media:
                    on_media(media)
                if fake.fail_after_upload:
                    raise fake.fail_after_upload
                post = {"id": f"p{len(fake.posts) + 1}", "media": media,
                        "platforms": list(platforms), "text": text}
                fake.posts.append(post)
                if fake.crash_after_create:
                    raise Crash()
                return fake.result(post)

            def find_by_media(self, media_id, platforms, skip=()):
                for post in fake.posts:
                    if post["media"] == media_id and post["id"] not in set(skip):
                        return fake.result(post)
                return None

        monkeypatch.setattr(ws, "WoopSocialPublisher", Publisher)
        monkeypatch.setattr(service, "make_client", lambda _d: AccountsOnly())
        monkeypatch.setattr(service, "resolve_project", lambda _db, _c: "proj1")

    def result(self, post):
        return FanOutResult(
            request_id=post["id"],
            outcomes=[PlatformOutcome(platform=p, state=self.outcome.get(p, "queued"))
                      for p in post["platforms"]],
        )


@pytest.fixture
def woop(monkeypatch):
    fake = FakeWoop()
    fake.install(monkeypatch)
    return fake


@pytest.fixture
def db(tmp_path):
    d = StateDB(tmp_path / "state.db")
    yield d
    d.close()


def clips(db, tmp_path: Path, n: int, video="vid") -> list[int]:
    db.upsert_video(video, title="t")
    ids = []
    for i in range(n):
        f = tmp_path / f"{video}{i}.mp4"
        f.write_bytes(b"v")
        ids.append(db.add_clip(video, i * 10.0, i * 10.0 + 8, 90 - i, f"hook {i}", path=str(f)))
    return ids


def publish(db, tmp_path, ids, platforms=("youtube",), **kwargs):
    return service.publish_clips(db, tmp_path, clip_ids=ids, platforms=list(platforms), **kwargs)


def states(db):
    return {(r["clip_id"], r["platform"]): r["state"]
            for r in db.conn.execute("SELECT clip_id, platform, state FROM clip_publishes")}


def test_twenty_clips_are_twenty_posts_and_a_rerun_sends_nothing(db, tmp_path, woop):
    ids = clips(db, tmp_path, 20)
    first = publish(db, tmp_path, ids, once=True, per_day=5)
    assert len(first["started"]) == 20
    again = publish(db, tmp_path, ids, once=True, per_day=5)
    assert again["started"] == []
    assert {s["reason"] for s in again["skipped"]} == {"already sent"}
    assert len(woop.posts) == 20


@pytest.mark.parametrize("hour", [9, 20, 23])
@pytest.mark.parametrize("platforms", [("youtube",), ("youtube", "tiktok")])
def test_separate_whole_clip_items_share_daily_schedule_and_viewer_credit(db, tmp_path, woop, monkeypatch, hour, platforms):
    from collections import Counter
    from datetime import datetime, timezone

    from publish import schedule

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            moment = datetime(2026, 10, 30, hour, tzinfo=timezone.utc)
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

    monkeypatch.setattr(service, "datetime", Clock)
    monkeypatch.setattr(schedule, "datetime", Clock)

    times = []
    for i in range(6):
        ids = clips(db, tmp_path, 1, video=f"tw_clip_Viewer{i}")
        # Template substitution is exercised through the real watch workflow
        # in test_automation; this transport/scheduler module needs no web layer.
        footer = "Clipped by RealViewer on twitch.tv/streamer"
        result = publish(db, tmp_path, ids, platforms=platforms, once=True, per_day=5, gap_hours=1, footer=footer)
        times.append(datetime.fromisoformat(result["started"][0]["scheduled_for"]))
        assert publish(db, tmp_path, ids, once=True, per_day=5)["started"] == []
    assert times == sorted(set(times))
    assert all((later - earlier).total_seconds() >= 3600 for earlier, later in zip(times, times[1:]))
    assert len({time.date() for time in times}) >= 2
    assert max(Counter(time.date() for time in times).values()) <= 5
    if hour == 9:
        assert Counter(time.date() for time in times).most_common(1)[0][1] == 5
    assert all("Clipped by RealViewer on twitch.tv/streamer" in post["text"] for post in woop.posts)


def test_only_the_platform_that_failed_is_sent_again(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    woop.outcome = {"youtube": "published", "tiktok": "failed", "instagram": "published"}
    publish(db, tmp_path, ids, platforms=("youtube", "tiktok", "instagram"), once=True)
    woop.outcome = {}
    publish(db, tmp_path, ids, platforms=("youtube", "tiktok", "instagram"), once=True)
    assert [p["platforms"] for p in woop.posts] == [
        ["youtube", "tiktok", "instagram"],
        ["tiktok"],
    ]


def test_a_person_publishing_again_still_means_it(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    woop.outcome = {"youtube": "published"}
    publish(db, tmp_path, ids)
    publish(db, tmp_path, ids)
    assert len(woop.posts) == 2


def test_a_person_publishing_again_while_the_post_waits_is_left_out(db, tmp_path, woop):
    """One row per clip and platform: a second send while the first still
    waits would hide the first from the schedule, so it is left out and the
    person is told why."""
    ids = clips(db, tmp_path, 1)
    publish(db, tmp_path, ids)
    out = publish(db, tmp_path, ids)
    assert len(woop.posts) == 1
    assert "already has a post waiting" in out["skipped"][0]["reason"]


def test_a_re_rendered_clip_counts_as_already_sent(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    publish(db, tmp_path, ids, once=True)
    clip = db.get_clip(ids[0])
    # Applying edits gives the same moment a new clip id.
    db.conn.execute("DELETE FROM clips WHERE id = ?", (ids[0],))
    new_id = db.add_clip("vid", clip["start_s"], clip["end_s"], 90, "hook", path=clip["path"])
    publish(db, tmp_path, [new_id], once=True)
    assert len(woop.posts) == 1


def test_a_send_is_written_down_before_it_goes(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    woop.crash_after_create = True
    with pytest.raises(Crash):
        publish(db, tmp_path, ids, once=True)
    row = db.conn.execute("SELECT state, media_id FROM clip_publishes").fetchone()
    assert (row["state"], row["media_id"]) == ("sending", "m1")
    # Running again before it is settled does not send it a second time.
    woop.crash_after_create = False
    publish(db, tmp_path, ids, once=True)
    assert len(woop.posts) == 1


def test_an_interrupted_send_that_reached_woopsocial_is_adopted(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    woop.crash_after_create = True
    with pytest.raises(Crash):
        publish(db, tmp_path, ids, once=True)
    settled = service.reconcile_sending(db, tmp_path, older_than=0)
    assert settled == {"adopted": 1, "failed": 0}
    row = db.conn.execute("SELECT state, request_id FROM clip_publishes").fetchone()
    assert (row["state"], row["request_id"]) == ("queued", "p1")
    woop.crash_after_create = False
    publish(db, tmp_path, ids, once=True)
    assert len(woop.posts) == 1


def test_an_interrupted_send_that_never_arrived_is_safe_to_send_again(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    woop.fail_after_upload = Crash()
    with pytest.raises(Crash):
        publish(db, tmp_path, ids, once=True)
    assert woop.posts == []
    assert service.reconcile_sending(db, tmp_path, older_than=0) == {"adopted": 0, "failed": 1}
    woop.fail_after_upload = None
    publish(db, tmp_path, ids, once=True)
    assert len(woop.posts) == 1


def test_a_send_stopped_before_its_upload_needs_no_lookup(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    db.record_clip_publish(ids[0], "youtube", {
        "provider": "woopsocial", "video_id": "vid", "state": "sending", "media_id": "",
    })
    assert service.reconcile_sending(db, tmp_path, older_than=0) == {"adopted": 0, "failed": 1}


def test_a_recent_send_is_left_alone(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    db.record_clip_publish(ids[0], "youtube", {"provider": "woopsocial", "state": "sending"})
    assert service.reconcile_sending(db, tmp_path) == {"adopted": 0, "failed": 0}


def test_a_refusal_is_a_failure_that_can_be_retried(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    woop.fail_before_upload = PublishError("Not connected")
    publish(db, tmp_path, ids, once=True)
    assert states(db) == {(ids[0], "youtube"): "failed"}
    woop.fail_before_upload = None
    publish(db, tmp_path, ids, once=True)
    assert len(woop.posts) == 1


def test_a_timeout_after_the_upload_waits_to_be_settled(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    timeout = PublishError("WoopSocial did not respond in time.")
    timeout.retryable = True
    woop.fail_after_upload = timeout
    publish(db, tmp_path, ids, once=True)
    assert states(db) == {(ids[0], "youtube"): "sending"}


def test_the_footer_goes_under_the_caption(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    publish(db, tmp_path, ids, once=True, footer="Full video: https://youtu.be/abc")
    assert woop.posts[0]["text"].endswith("Full video: https://youtu.be/abc")


def test_a_background_run_does_not_change_the_dialogs_platforms(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    service.save_settings(db, {"platforms": ["tiktok"]})
    publish(db, tmp_path, ids, platforms=("youtube",), once=True, remember=False)
    assert service.load_settings(db)["platforms"] == ["tiktok"]


def test_a_send_in_progress_holds_its_slot_in_the_schedule(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    db.record_clip_publish(ids[0], "youtube", {
        "provider": "woopsocial", "state": "sending", "scheduled_for": "2099-01-01T09:00:00+00:00",
    })
    assert service.committed_times(db) == ["2099-01-01T09:00:00+00:00"]


def test_platform_fanout_holds_one_slot_but_distinct_clips_hold_separate_slots(db, tmp_path):
    ids = clips(db, tmp_path, 2)
    when = "2099-01-01T09:00:00+00:00"
    for clip_id in ids:
        for platform in ("youtube", "tiktok"):
            db.record_clip_publish(clip_id, platform, {
                "provider": "woopsocial", "state": "queued", "scheduled_for": when,
            })
    assert service.committed_times(db) == [when, when]


# ---- captions a creator can leave running -------------------------------------


def test_a_failed_metadata_run_writes_no_clip_from_caption():
    """Seven TikTok posts went out as "Clip from: my brother exposes me…
    #clips" and were flagged as unoriginal content."""
    from analysis.metadata import generate_metadata
    from core.models import ClipCandidate

    class Broken:
        def generate(self, prompt, json_mode=False):
            raise RuntimeError("model returned nothing")

    meta = generate_metadata(
        ClipCandidate(start=0, end=10, score=80, hook="He finally admits it"),
        [type("S", (), {"start": 0, "end": 10, "text": "words"})()],
        "my brother exposes me",
        Broken(),
    )
    assert meta.title == "He finally admits it"
    assert meta.description == "" and meta.hashtags == []


def test_an_old_clip_from_caption_is_never_sent(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    db.conn.execute(
        "UPDATE clips SET title = 'He finally admits it', "
        "description = 'Clip from: my brother exposes me', hashtags = ? WHERE id = ?",
        ('["#clips", "#creatorname"]', ids[0]),
    )
    db.conn.commit()
    publish(db, tmp_path, ids)
    text = woop.posts[0]["text"]
    assert "Clip from" not in text and "#clips" not in text
    assert "He finally admits it" in text and "#creatorname" in text


def test_a_clips_tag_someone_chose_is_left_alone(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    db.conn.execute("UPDATE clips SET description = 'A real one', hashtags = ? WHERE id = ?",
                    ('["#clips"]', ids[0]))
    db.conn.commit()
    publish(db, tmp_path, ids)
    assert "#clips" in woop.posts[0]["text"]


def test_the_creators_own_hashtags_lead_every_caption(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    db.conn.execute("UPDATE clips SET hashtags = ? WHERE id = ?",
                    ('["#funny", "#Twitch"]', ids[0]))
    db.conn.commit()
    publish(db, tmp_path, ids, lead_hashtags=["#creatorname", "twitch"])
    line = woop.posts[0]["text"].splitlines()[-1]
    assert line == "#creatorname #twitch #funny"


def test_only_my_hashtags_leaves_out_the_models(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    db.conn.execute("UPDATE clips SET hashtags = ? WHERE id = ?", ('["#funny"]', ids[0]))
    db.conn.commit()
    publish(db, tmp_path, ids, lead_hashtags=["#creatorname"], ai_hashtags=False)
    assert woop.posts[0]["text"].splitlines()[-1] == "#creatorname"


def test_the_first_post_of_each_day_goes_out_at_the_chosen_time():
    from datetime import datetime, timedelta

    now = datetime(2026, 9, 24, 7, 0).astimezone()
    first = service.first_slot_at("09:30", now=now).astimezone()
    assert (first.hour, first.minute, first.date()) == (9, 30, now.date())
    # Too close to the lead time today: tomorrow.
    late = service.first_slot_at("07:05", now=now).astimezone()
    assert late.date() == (now + timedelta(days=1)).date() and late.hour == 7


def test_a_daily_schedule_keeps_to_the_chosen_time(db):
    from datetime import datetime

    times = [datetime.fromisoformat(t).astimezone()
             for t in service.schedule_times(db, 4, per_day=2, gap_hours=1, day_start="09:00")]
    assert [(t.hour, t.minute) for t in times] == [(9, 0), (10, 0), (9, 0), (10, 0)]
    assert (times[2] - times[0]).days == 1


@pytest.mark.parametrize("evening,next_morning", [
    ((2026, 10, 31, 20, 0), (2026, 11, 1, 9, 0)),
    ((2026, 3, 7, 20, 0), (2026, 3, 8, 9, 0)),
])
def test_first_slot_tomorrow_uses_that_dates_local_offset(evening, next_morning):
    from datetime import datetime, timezone

    now = datetime(*evening).astimezone()
    expected = datetime(*next_morning).astimezone(timezone.utc)
    assert service.first_slot_at("09:00", now=now) == expected



def test_hashtags_the_model_ran_together_are_split():
    from analysis.metadata import _clean_hashtags

    assert _clean_hashtags(["#creatorname#drama#apology", "#Late Night"]) == [
        "#creatorname", "#drama", "#apology", "#late", "#night"]


def test_an_old_clip_with_run_together_hashtags_posts_them_separately(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    db.conn.execute("UPDATE clips SET hashtags = ? WHERE id = ?",
                    ('["#creatorname#drama#apology"]', ids[0]))
    db.conn.commit()
    publish(db, tmp_path, ids)
    assert woop.posts[0]["text"].splitlines()[-1] == "#creatorname #drama #apology"


# ---- what each post said, and who could see it ------------------------------------
#
# A campaign's rules are about the post: a hashtag it has to carry, and that it
# is public. Neither could be checked while the caption was thrown away and the
# requested visibility was never written down.


def rows(db):
    return {r["platform"]: r for r in db.conn.execute("SELECT * FROM clip_publishes")}


def test_the_caption_and_the_visibility_asked_for_are_kept(db, tmp_path, woop):
    ids = clips(db, tmp_path, 1)
    publish(db, tmp_path, ids, platforms=("youtube", "tiktok", "instagram"),
            overrides={"youtube": {"privacy": "unlisted"},
                       "tiktok": {"privacyLevel": "SELF_ONLY"}})
    got = rows(db)
    assert {p: r["caption"] for p, r in got.items()} == dict.fromkeys(
        ("youtube", "tiktok", "instagram"), woop.posts[0]["text"])
    assert {p: r["visibility"] for p, r in got.items()} == {
        "youtube": "unlisted", "tiktok": "private", "instagram": "default"}


def test_a_spread_run_records_each_posts_time(db, tmp_path, woop):
    ids = clips(db, tmp_path, 2)
    out = publish(db, tmp_path, ids, once=True, per_day=5)
    times = {s["clip_id"]: s["scheduled_for"] for s in out["started"]}
    recorded = {r["clip_id"]: r["scheduled_for"]
                for r in db.conn.execute("SELECT clip_id, scheduled_for FROM clip_publishes")}
    assert recorded == times and all(times.values())


def test_a_send_written_down_before_it_goes_carries_its_caption(db, tmp_path, woop):
    """So a post reconcile_sending adopts after a stop still says what it said."""
    ids = clips(db, tmp_path, 1)
    woop.crash_after_create = True
    with pytest.raises(Crash):
        publish(db, tmp_path, ids, once=True,
                overrides={"youtube": {"privacy": "private"}})
    service.reconcile_sending(db, tmp_path, older_than=0)
    row = rows(db)["youtube"]
    assert (row["state"], row["request_id"]) == ("queued", "p1")
    assert row["caption"] == woop.posts[0]["text"]
    assert row["visibility"] == "private"
    assert (row["video_id"], row["start_s"], row["end_s"]) == ("vid", 0.0, 8.0)


@pytest.mark.parametrize("provider, platform, override, expected", [
    ("woopsocial", "youtube", {"privacy": "public"}, "public"),
    ("woopsocial", "youtube", {"privacy": "unlisted"}, "unlisted"),
    ("woopsocial", "youtube", {"privacy": "private"}, "private"),
    ("woopsocial", "tiktok", {"privacyLevel": "PUBLIC_TO_EVERYONE"}, "public"),
    ("woopsocial", "tiktok", {"privacyLevel": "MUTUAL_FOLLOW_FRIENDS"}, "friends"),
    ("woopsocial", "tiktok", {"privacyLevel": "FOLLOWER_OF_CREATOR"}, "friends"),
    ("woopsocial", "tiktok", {"privacyLevel": "SELF_ONLY"}, "private"),
    # Not WoopSocial's TikTok field, so it was never sent.
    ("woopsocial", "tiktok", {"privacy": "SELF_ONLY"}, "default"),
    ("woopsocial", "youtube", {}, "default"),
    ("woopsocial", "instagram", {"privacy": "private"}, "default"),
    ("upload_post", "youtube", {"privacy": "unlisted"}, "unlisted"),
    ("upload_post", "tiktok", {"privacy": "SELF_ONLY"}, "private"),
    ("upload_post", "tiktok", {"privacy": "MUTUAL_FOLLOW_FRIENDS"}, "friends"),
    ("upload_post", "tiktok", {}, "default"),
    # LinkedIn's is "visibility"; a value outside the vocabulary is kept as
    # it came, so a connections-only post is never read as public.
    ("upload_post", "linkedin", {"visibility": "PUBLIC"}, "public"),
    ("upload_post", "linkedin", {"visibility": "CONNECTIONS"}, "connections"),
    ("upload_post", "facebook", {"privacy": "private"}, "default"),
])
def test_each_privacy_override_is_recorded_in_one_vocabulary(provider, platform, override, expected):
    from server import posts

    assert posts.requested_visibility(provider, platform, {platform: override}) == expected


def test_a_send_written_down_before_it_goes_starts_the_clock_again(db, tmp_path, woop):
    """A clip sent again 20 days after a failure is due from this send: the
    "sending" row is the one reconcile_sending later adopts, so it carries the
    send's time, not the first one's."""
    ids = clips(db, tmp_path, 1)
    woop.fail_before_upload = PublishError("Not connected")
    publish(db, tmp_path, ids, once=True)
    db.conn.execute("UPDATE clip_publishes SET created_at = '2026-01-01T08:00:00'")
    db.conn.commit()

    woop.fail_before_upload = None
    timeout = PublishError("WoopSocial did not respond in time.")
    timeout.retryable = True
    woop.fail_after_upload = timeout
    publish(db, tmp_path, ids, once=True)

    row = rows(db)["youtube"]
    assert row["state"] == "sending"
    assert row["created_at"] > "2026-01-02"
