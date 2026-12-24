"""Clipto Mining, both halves together: from a watched channel's new video to
its links in the campaign. The real watcher, look-up, joining, posting and link
thread, against stand-ins for the campaign sites, their connection and
WoopSocial, on a clock that only moves when told. Everybody is invented.

Promised here: one join, one job, one post and one link per clip and platform,
wherever the engine ends; what happens to posts and links when the campaign
ends early, the switch goes off, or "Stop these too" is pressed."""

import json
import os
import urllib.parse
from collections import Counter

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("requests")

from clipto_desk import Desk, Ended, Killer, moonpetal
from fakes.clipto_world import World

from campaigns import content_rewards as cr
from campaigns.discord_oauth import PendingSignIns
from publish import woopsocial
from server import clipto_links, woopsocial_service
from server.clipto_page import Page

HOUR = 3600.0
REAL = woopsocial.WoopSocialPublisher, woopsocial_service.make_client, woopsocial_service.resolve_project


class Joined(Desk):
    def __init__(self, tmp_path, monkeypatch, world, **publish):
        self.world = world
        world.woop.clock = world.cr.clock = lambda: self.now
        self.links = None
        super().__init__(tmp_path, monkeypatch, world.sites)
        for name, value in world.env().items():
            if name.startswith("CLIPS_KITTY_TEST"):
                monkeypatch.setenv(name, value)
        monkeypatch.setattr(woopsocial, "WoopSocialPublisher", REAL[0])     # the real client, to its stand-in
        monkeypatch.setattr(woopsocial_service, "make_client", REAL[1])
        monkeypatch.setattr(woopsocial_service, "resolve_project", REAL[2])
        woopsocial_service.save_key(tmp_path, "k" * 40)
        self.run(lambda d: woopsocial_service.save_settings(d, {"enabled": True}))
        self.settings(mode="auto", **{"spread": False, "max_posts": 2, **publish})
        self.run(self._connect)

    def _connect(self, d) -> None:
        http, pending = cr.Http(), PendingSignIns()
        back = self.world.cr.approve(cr.start_sign_in(self.dir, http, pending, port=8765, now=self.now))
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(back).query))
        cr.finish_sign_in(d, self.dir, http, pending, state=q["state"], code=q["code"], iss=q["iss"], now=self.now)

    def start(self) -> None:
        super().start()
        self.links = clipto_links.Links(self.dir, bridge=lambda: self.browser, clock=lambda: self.now)

    def look(self) -> None:
        super().look()
        self.run(self.links.look)

    def whole(self) -> None:
        super().whole()
        for _ in range(4):
            self.round(60)

    def view(self) -> dict:
        page = Page(None, self.dir, bridge=self.browser, look=None, broadcaster=None, port=8765,
                     clock=lambda: self.now)
        return self.run(lambda d: page.view(d, d.get_watch(self.watch)))

    def outside(self) -> dict:
        """What reached the outside, each with how often."""
        posts = Counter((p["content"][0]["text"].split("\n")[0], c["platform"].lower())
                        for p in self.world.woop.posts.values() for c in p["socialAccountPosts"])
        return {"joins": len(self.world.sites.joins), "posts": posts,
                "links": Counter(s["post"]["url"] for s in self.world.cr.submissions)}

    def once(self, clips=(0, 60)) -> None:
        got = self.outside()
        assert got["joins"] == 1 and len(self.jobs()) == 1
        assert got["posts"] == {(f"#ad Moment {n}", p): 1 for n in clips for p in ("youtube", "tiktok")}
        assert len(got["links"]) == 2 * len(clips) and set(got["links"].values()) == {1}


@pytest.fixture
def world():
    with World(person=False, publish_after=0) as world:
        world.sites.add(moonpetal())
        yield world


def test_from_a_new_video_to_its_links(tmp_path, monkeypatch, world):
    desk = Joined(tmp_path, monkeypatch, world)
    desk.post()
    desk.whole()
    desk.once()
    said = desk.view()
    assert said["in"] == 4 and said["left"] == {"posts": 0, "links": 0}
    assert Counter(e["what"] for e in said["happened"]) == {"in": 4, "joined": 1}
    desk.until(8 * HOUR, every=HOUR / 2)
    desk.once()


SPACED = {"spread": True, "gap_hours": 3, "per_day": 5, "day_start": "", "max_posts": 2}


def _one_out(tmp_path, monkeypatch, world, without="nothing") -> Joined:
    """Two clips three hours apart: the first is out with its links in."""
    desk = Joined(tmp_path, monkeypatch, world, **SPACED)
    desk.set(clipto_without=without)
    desk.post()
    desk.whole()
    desk.until(HOUR / 2, every=60)
    got = desk.outside()
    assert len(got["links"]) == 2 and len(got["posts"]) == 4
    return desk


@pytest.mark.parametrize("without", ["nothing", "normal"])
def test_the_campaign_ends_early(tmp_path, monkeypatch, world, without):
    desk = _one_out(tmp_path, monkeypatch, world, without)
    for one in world.sites.campaigns.values():
        one["status"] = "paused"
    desk.until(1.6 * HOUR, every=300)
    left = 4 if without == "normal" else 2
    assert sum(desk.outside()["posts"].values()) == left
    desk.until(5 * HOUR, every=600)
    got = desk.outside()
    assert len(got["links"]) == 2 and sum(got["posts"].values()) == left        # none of the second clip's links
    assert desk.item()["clipto_state"] == "ended"
    said = desk.view()
    assert "ended" in {e["what"] for e in said["happened"]} and said["left"] == {"posts": 0, "links": 0}


def test_switched_off_what_is_planned_still_goes_out_and_in(tmp_path, monkeypatch, world):
    desk = _one_out(tmp_path, monkeypatch, world)
    from server import clipto

    desk.run(lambda d: clipto.switch_off(d, d.get_watch(desk.watch)))
    desk.round(60)
    said = desk.view()
    assert not said["on"] and said["left"] == {"posts": 1, "links": 2}
    desk.until(4 * HOUR, every=300)
    desk.once()
    assert desk.view()["left"] == {"posts": 0, "links": 0}
    asked = len(world.sites.log), len(world.cr.log)
    desk.post("v2")
    desk.until(2 * HOUR, every=600)
    assert (len(world.sites.log), len(world.cr.log)) == asked           # off: no request at all
    assert desk.run(lambda d: d.get_watch(desk.watch)["clipto_stopping"]) == 0


def test_stop_these_too(tmp_path, monkeypatch, world):
    desk = _one_out(tmp_path, monkeypatch, world)
    from server import clipto

    desk.run(lambda d: clipto.switch_off(d, d.get_watch(desk.watch)))
    desk.round(60)
    desk.run(lambda d: clipto.stop_these(d, d.get_watch(desk.watch)))
    desk.until(5 * HOUR, every=600)
    got = desk.outside()
    assert sum(got["posts"].values()) == 2 and len(got["links"]) == 2 and desk.view()["left"] == {"posts": 0, "links": 0}


def _by_hand(desk, n=0, **kw) -> None:
    """The person posts the video's nth clip to TikTok from the Library."""
    def send(d):
        clip = [r["id"] for r in d.clips_for_video("v1")][n]
        woopsocial_service.publish_clips(d, desk.dir, clip_ids=[clip], platforms=["tiktok"], **kw)
    desk.run(send)


@pytest.mark.parametrize("off", [False, True])
def test_a_clip_posted_by_hand_later_is_the_persons(tmp_path, monkeypatch, world, off):
    from server import clipto

    desk = Joined(tmp_path, monkeypatch, world)
    desk.settings(platforms=["youtube"], mode="auto", spread=False, max_posts=2)
    desk.post()
    desk.whole()
    links = desk.outside()["links"]
    assert len(links) == 2
    if off:         # another channel keeps its switch on
        desk.feed.listings["other"] = []
        other = desk.env.add("other", "twitch")["id"]
        desk.run(lambda d: d.set_watch(other, clipto="on"))
        desk.run(lambda d: clipto.switch_off(d, d.get_watch(desk.watch)))
    desk.until(24 * HOUR, every=HOUR)
    _by_hand(desk)
    desk.until(HOUR, every=300)
    assert desk.outside()["posts"]["Moment 0", "tiktok"] == 1 and desk.outside()["links"] == links


def test_a_clip_posted_by_hand_first_is_the_persons(tmp_path, monkeypatch, world):
    desk = Joined(tmp_path, monkeypatch, world)
    desk.post()
    desk.round(16 * 60)
    desk.round(60)
    desk.work()
    _by_hand(desk)
    desk.until(HOUR / 2, every=60)
    got = desk.outside()
    assert got["posts"] == {("Moment 0", "tiktok"): 1, ("#ad Moment 0", "youtube"): 1, ("#ad Moment 60", "youtube"): 1,
                            ("#ad Moment 60", "tiktok"): 1}
    assert len(got["links"]) == 3


@pytest.mark.parametrize("how", ["ends", "stop these too"])
def test_a_post_scheduled_by_hand_stays(tmp_path, monkeypatch, world, how):
    from datetime import datetime, timezone

    from server import clipto

    desk = Joined(tmp_path, monkeypatch, world, **SPACED)
    desk.settings(platforms=["youtube"], mode="auto", **SPACED)
    desk.post()
    desk.whole()
    _by_hand(desk, start_at=datetime.fromtimestamp(desk.now + 48 * HOUR, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    if how == "ends":
        for one in world.sites.campaigns.values():
            one["status"] = "paused"
    else:
        desk.run(lambda d: clipto.switch_off(d, d.get_watch(desk.watch)))
        desk.round(60)
        desk.run(lambda d: clipto.stop_these(d, d.get_watch(desk.watch)))
    desk.until(2 * HOUR, every=300)
    assert desk.outside()["posts"] == {("#ad Moment 0", "youtube"): 1, ("Moment 0", "tiktok"): 1}
    assert desk.item()["clipto_state"] == "ended" and desk.view()["left"] == {"posts": 0, "links": 0}
    if how != "ends":
        assert desk.run(lambda d: d.get_watch(desk.watch)["clipto_stopping"]) == 0


@pytest.mark.parametrize("by_person", [False, True])
def test_a_campaign_post_sent_again_is_still_the_campaigns(tmp_path, monkeypatch, world, by_person):
    from server import publish_retry

    desk = Joined(tmp_path, monkeypatch, world)
    desk.post()
    desk.round(16 * 60)
    desk.round(60)
    desk.work()
    # No room on the first try: nothing reached WoopSocial.
    from publish.errors import StorageFull
    start = woopsocial.WoopSocialPublisher.start
    def full(*a, **k):
        raise StorageFull("full")
    monkeypatch.setattr(woopsocial.WoopSocialPublisher, "start", full)
    desk.round(60)
    monkeypatch.setattr(woopsocial.WoopSocialPublisher, "start", start)
    waiting = desk.run(lambda d: d.conn.execute("SELECT * FROM clip_publishes").fetchall())
    assert {r["state"] for r in waiting} == {"waiting_space"} and len(waiting) == 4
    for row in waiting:
        assert desk.run(lambda d, r=row: publish_retry.retry_row(d, desk.dir, r, by_person=by_person))["sent"]
    desk.until(HOUR / 2, every=60)
    desk.once()


def _ended_at(folder, monkeypatch, at: int, after: bool) -> bool:
    """The whole way with the engine ended at write number `at`, started again
    and left alone. False when the way has no such write."""
    folder.mkdir()
    with World(person=False, publish_after=0) as world:
        world.sites.add(moonpetal())
        killer = Killer(monkeypatch)
        desk = Joined(folder, monkeypatch, world)
        desk.post()
        killer.count, killer.at, killer.after = 0, at, after
        ended = False
        try:
            desk.whole()
        except Ended:
            ended = True
        killer.alive()
        if ended:
            desk.restart()
            for _ in range(2):
                desk.whole()
            desk.until(HOUR, every=300)
        desk.once()
    monkeypatch.undo()
    return ended


#: Every STEP-th write in a test run. With 1, every one of them (minutes).
STEP = int(os.environ.get("CLIPTO_EVERY_WRITE") or 9)


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("part", range(6))
def test_ended_anywhere_on_the_whole_way(tmp_path, monkeypatch, part, after):
    at, ran = 1 + part * STEP, 0
    while _ended_at(tmp_path / str(at), monkeypatch, at, after):
        ran, at = ran + 1, at + 6 * STEP
    assert ran >= 1


def test_nothing_secret_is_kept_beside_the_library(tmp_path, monkeypatch, world):
    desk = Joined(tmp_path, monkeypatch, world)
    desk.post()
    desk.whole()
    text = json.dumps(desk.view())
    assert not any(token in text for token in [*world.cr.access, *world.cr.refresh])
