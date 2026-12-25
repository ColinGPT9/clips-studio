"""Clipto Mining and the publisher: when a waiting post is asked about, and
taking what waits off the schedule (server/clipto_links.py).

WoopSocial is the stand-in on 127.0.0.1, posts are made through its own API,
and the clock is the test's. Names are made up.
"""

from datetime import datetime

import pytest

pytest.importorskip("requests")
from clipto_rig import Rig, made_for_campaign, stamp
from fakes.content_rewards_standin import ContentRewards
from fakes.woopsocial_standin import WoopSocialStandIn

from core.state import StateDB
from publish.errors import PostGone, PublishError
from publish.uploadpost import FanOutResult, PlatformOutcome
from publish.woopsocial import WoopSocialClient
from server import clipto_links as cl
from server import woopsocial_service as woop

ACCOUNT = {"youtube": "acct1", "tiktok": "acct2"}
WHY = "The campaign ended"


@pytest.fixture
def rig(tmp_path, monkeypatch):
    publisher = WoopSocialStandIn().start()
    with ContentRewards() as server:
        for name, value in {**server.env(), woop.TEST_URL_ENV: publisher.url}.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(woop, "load_key", lambda _dir: "example-key")
        made = Rig(tmp_path, server)
        made.woop, publisher.clock = publisher, lambda: made.now
        woop.save_settings(made.db, {"enabled": True, "project_id": "proj1"})
        made.sign_in()
        yield made
        made.db.close()
    publisher.stop()


def schedule(rig, clip: int, *platforms: str, at: float, by_hand: bool = False) -> str:
    """The clip on WoopSocial for this time, as a publish writes it down: the
    campaign's own, or the person's."""
    post = rig.woop._create({"schedule": {"type": "SCHEDULE_FOR_LATER", "scheduledFor": stamp(at)}, "socialAccounts": [
        {"platform": p.upper(), "socialAccountId": ACCOUNT[p]} for p in platforms]})
    woop.record_outcomes(rig.db, clip, rig.db.get_clip(clip), FanOutResult(request_id=post["id"], outcomes=[
        PlatformOutcome(platform=p, state="queued") for p in platforms]), scheduled_for=stamp(at), project_id="proj1")
    # Written on the test's clock too: a slow PC must not make the post look due later.
    rig.db.conn.execute("UPDATE clip_publishes SET created_at = ? WHERE clip_id = ?",
                        (datetime.fromtimestamp(rig.now).isoformat(timespec="seconds"), clip))
    rig.db.conn.commit()
    if not by_hand:
        made_for_campaign(rig.db, clip)
    return post["id"]


def state(rig, clip: int, platform: str = "youtube") -> str:
    return rig.db.conn.execute("SELECT state FROM clip_publishes WHERE clip_id = ? AND platform = ?",
                               (clip, platform)).fetchone()["state"]


# ---- when a post is asked about -------------------------------------------------------------------------

@pytest.mark.parametrize("late", [10, 130, 400, 1200, 1600])
def test_a_link_is_in_within_two_minutes_of_being_there(rig, late):
    due = rig.now + 1800
    _item, (clip,) = rig.video(rig.campaign())
    rig.woop.publish_after = late
    post = schedule(rig, clip, "youtube", at=due)
    rig.until(1800 + 40)
    assert rig.woop.asked_about(post) == 0          # not one question before its time
    while not rig.server.submissions and rig.now < due + 3600:
        rig.until(5)
    assert rig.server.submissions and 0 <= rig.now - (due + late) <= 125
    asked = rig.woop.asked_about(post)
    assert asked <= 10 + 9 + 1
    rig.until(3600, every=60)
    assert rig.woop.asked_about(post) == asked and rig.server.called("create_my_submission") == 1


def test_a_link_of_half_an_hour_and_more_is_still_sent_once(rig):
    due = rig.now + 60
    _item, (clip,) = rig.video(rig.campaign())
    rig.woop.publish_after = 31 * 60
    schedule(rig, clip, "youtube", at=due)
    rig.until(60 + 60 * 60)
    row = rig.row()
    rig.server.posted[row["post_url"]] = due
    assert rig.server.called("create_my_submission") == 1 and row["status"] == "awaiting_confirmation"


def test_the_site_says_a_link_is_too_old(rig):
    due = rig.now + 60
    _item, (clip,) = rig.video(rig.campaign())
    rig.woop.publish_after = 31 * 60
    post = schedule(rig, clip, "youtube", at=due)
    number = "".join(c for c in rig.woop.posts[post]["socialAccountPosts"][0]["socialAccountPostId"] if c.isdigit())
    from fakes.woopsocial_standin import LINKS
    rig.server.posted[LINKS["YOUTUBE"].format(number)] = due
    rig.until(3 * 3600, every=20)
    assert rig.server.called("create_my_submission") == 1
    assert (rig.row()["status"], rig.row()["status_reason"]) \
        == ("failed", f"{cl.REFUSED}: Submit a post within 30 minutes of posting it.")


def test_ordinary_posts_are_not_asked_about(rig):
    """The other clips of the library keep the publisher's own times."""
    campaign = rig.campaign()
    _item, (theirs,) = rig.video(campaign)
    rig.db.upsert_video("mine", title="Mine")
    mine = rig.db.add_clip("mine", 0, 30, 90, "hook")
    first, other = (schedule(rig, c, "youtube", at=rig.now + 60, by_hand=c == mine) for c in (theirs, mine))
    rig.until(3600, every=20)
    assert rig.woop.asked_about(first) and rig.woop.asked_about(other) == 0


def test_a_post_for_two_platforms_is_asked_about_once_a_look(rig):
    _item, (clip,) = rig.video(rig.campaign())
    post = schedule(rig, clip, "youtube", "tiktok", at=rig.now)
    rig.look()
    rig.now += 60
    rig.look()
    assert len(rig.rows()) == 2 and rig.woop.asked_about(post) == 1


def test_a_post_moved_to_another_time_is_followed_there(rig):
    _item, (clip,) = rig.video(rig.campaign())
    post = schedule(rig, clip, "youtube", at=rig.now + 6 * 3600)
    rig.look()
    rig.db.record_clip_publish(clip, "youtube", {"scheduled_for": stamp(rig.now + 600)})
    rig.woop.move(post, stamp(rig.now + 600))
    rig.woop.publish_after = 5
    rig.until(600 + 60)
    assert rig.row()["status"] == "awaiting_confirmation"


def test_the_publisher_out_of_reach_stops_nothing(rig):
    due = rig.now
    _item, (clip,) = rig.video(rig.campaign())
    schedule(rig, clip, "youtube", at=due)
    rig.woop.publish_after = 1
    rig.woop.fail_next = [(500, {"code": "INTERNAL", "message": "no"})] * 3
    rig.until(600)
    assert rig.row()["status"] == "awaiting_confirmation"


# ---- taking posts off --------------------------------------------------------------------------------------

@pytest.fixture
def three(rig):
    """A campaign video with a clip that is out, one due soon and one for later."""
    rig.woop.publish_after = 5
    rig.item, rig.clips = rig.video(rig.campaign(), clips=3)
    rig.posts = [schedule(rig, c, "youtube", at=rig.now + s)
                 for c, s in zip(rig.clips, (0, 300, 7200), strict=True)]
    rig.now += 50
    rig.look()
    return rig


def test_only_what_waits_comes_off(three):
    rig = three
    freed = stamp(rig.now - 50 + 7200)
    assert cl.take_off(rig.db, rig.item, WHY) == 0
    assert [state(rig, c) for c in rig.clips] == ["published", "queued", "removed"]
    assert list(rig.woop.posts) == rig.posts[:2]
    assert len(rig.woop.requests("DELETE")) == 1
    assert [r["status"] for r in rig.rows()] == ["awaiting_confirmation", "cancelled", "cancelled"]
    assert rig.rows()[2]["status_reason"] == WHY
    # Its time is free for the next one.
    assert woop.freed_times(rig.db) == [freed]
    rig.until(3600, every=60)
    assert cl.take_off(rig.db, rig.item, WHY) == 0 and len(rig.woop.requests("DELETE")) == 1
    assert [state(rig, c) for c in rig.clips][2] == "removed" and rig.server.called("create_my_submission") == 1


@pytest.mark.parametrize("answer, waits, then", [
    ((404, {"code": "POST_NOT_FOUND", "message": "gone"}), 0, "removed"),
    ((409, {"code": "POST_NOT_DELETABLE", "message": "started"}), 0, "queued"),
    ((500, {"code": "INTERNAL", "message": "no"}), 1, "queued"),
    ((429, {"code": "RATE_LIMITED", "message": "slow"}), 1, "queued")])
def test_what_the_publisher_answers(three, answer, waits, then):
    rig = three
    rig.woop.fail_next = [answer]
    assert cl.take_off(rig.db, rig.item, WHY) == waits
    assert state(rig, rig.clips[2]) == then
    if waits:
        assert cl.take_off(rig.db, rig.item, WHY) == 0 and state(rig, rig.clips[2]) == "removed"


def test_a_post_with_a_platform_that_is_out_stays(rig):
    item, (clip,) = rig.video(rig.campaign())
    post = schedule(rig, clip, "youtube", "tiktok", at=rig.now + 7200)
    rig.db.record_clip_publish(clip, "tiktok", {"state": "published"})
    assert cl.take_off(rig.db, item, WHY) == 0
    assert state(rig, clip) == "queued" and post in rig.woop.posts and not rig.woop.requests("DELETE")


@pytest.mark.parametrize("fields, waits, then", [
    ({"state": "waiting_space"}, 0, "removed"), ({"state": "failed", "retry_at": "2026-12-30 10:00:00"}, 0, "removed"),
    ({"state": "failed"}, 0, "failed"), ({"state": "sending"}, 1, "sending")])
def test_posts_that_are_not_on_woopsocial(rig, fields, waits, then):
    item, (clip,) = rig.video(rig.campaign())
    rig.db.record_clip_publish(clip, "youtube", {"provider": "woopsocial", "video_id": "vid1", "start_s": 0.0,
                                                 "end_s": 30.0, "scheduled_for": stamp(rig.now + 7200), "campaign_id": 1,
                                                 **fields})
    rig.look()
    assert cl.take_off(rig.db, item, WHY) == waits and state(rig, clip) == then
    assert not rig.woop.requests("DELETE")


def test_a_clip_of_another_video_and_the_persons_own_posts_stay(rig):
    campaign = rig.campaign()
    first, (one, own) = rig.video(campaign, clips=2)
    _second, (two,) = rig.video(campaign)
    for c in (one, two):
        schedule(rig, c, "youtube", at=rig.now + 7200)
    rig.look()
    # Scheduled by hand afterwards, one of the chosen clips: not one the switch made.
    rig.db.set_watch_item(first, chosen_clips="[[0.0, 30.0], [40.0, 70.0]]")
    schedule(rig, own, "youtube", at=rig.now + 7200, by_hand=True)
    rig.look()
    assert len(rig.rows()) == 2
    cl.take_off(rig.db, first, WHY)
    assert [state(rig, c) for c in (one, two, own)] == ["removed", "queued", "queued"]


def test_a_clip_posted_again_by_hand_before_its_link_is_known(rig):
    """The library keeps one post per clip and place: the campaign's is gone from it."""
    _item, (clip,) = rig.video(rig.campaign())
    schedule(rig, clip, "youtube", at=rig.now + 600)
    rig.look()
    schedule(rig, clip, "youtube", at=rig.now, by_hand=True)
    rig.woop.publish_after = 5
    rig.until(1200, every=30)
    assert [(r["status"], r["status_reason"]) for r in rig.rows()] == [("cancelled", cl.POSTED_AGAIN)]
    assert rig.server.called("create_my_submission") == 0


def test_links_alone_can_be_cancelled_and_the_posts_go_out(rig):
    item, (clip,) = rig.video(rig.campaign())
    schedule(rig, clip, "youtube", at=rig.now + 60)
    rig.look()
    rig.db.set_watch_item(item, clipto_state="ended")
    cl.cancel_links(rig.db, item, WHY)
    rig.woop.publish_after = 5
    rig.until(1200, every=30)
    assert (rig.row()["status"], state(rig, clip)) == ("cancelled", "queued")       # the publisher's own thread sees it out
    assert not rig.woop.requests("DELETE") and rig.server.called("create_my_submission") == 0


def test_a_link_on_its_way_is_not_cancelled(rig):
    url = rig.post(rig.campaign())
    rig.links._attach(rig.db)
    rig.db.set_submission(1, status="sending", submit_key="k", post_url=url, sending_started_at=rig.now)
    cl.cancel_links(rig.db, 1, WHY)
    assert rig.row()["status"] == "sending"


def test_what_is_left(rig):
    item, clips = rig.video(rig.campaign(), clips=2)
    for c in clips:
        schedule(rig, c, "youtube", "tiktok", at=rig.now + 7200)
    rig.look()
    watch = rig.db.get_watch_item(item)["watch_id"]
    assert cl.left(rig.db, watch) == {"posts": 2, "links": 4}
    cl.take_off(rig.db, item, WHY)
    assert cl.left(rig.db, watch) == {"posts": 0, "links": 0}


# ---- the call itself -------------------------------------------------------------------------------------------

def test_taking_a_post_off_woopsocial(rig):
    client = WoopSocialClient("example-key", base_url=rig.woop.url)
    keep, go = (schedule(rig, rig.video(1)[1][0], "youtube", at=rig.now + 7200) for _ in range(2))
    client.delete_post(go)
    assert list(rig.woop.posts) == [keep] and rig.woop.requests("DELETE") == [("DELETE", f"/posts/{go}", "")]
    with pytest.raises(PostGone):
        client.delete_post(go)
    rig.woop.set_status(keep, "SENDING")
    with pytest.raises(PublishError) as said:
        client.delete_post(keep)
    assert said.value.status == 409


# ---- one post, one campaign ---------------------------------------------------------------------------------------

def test_the_library_takes_one_site_campaign_for_a_post(tmp_path):
    db = StateDB(tmp_path / "state.db")
    one, two = (db.keep_site_campaign("content_rewards", u, u) for u in ("a", "b"))
    mine = db.insert_campaign("Mine")
    post = ("vid", 0, 30, "youtube")
    first = db.insert_submission(one, *post, method="content_rewards")
    assert first and db.insert_submission(two, *post, method="content_rewards") is None
    assert db.insert_submission(two, "vid", 0, 30, "tiktok") and db.insert_submission(mine, *post)
    db.set_submission(first, status="cancelled")
    assert db.insert_submission(two, *post)
    db.close()
